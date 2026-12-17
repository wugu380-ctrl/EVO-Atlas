"""Local-only learning by default. Only a user-selected summary may be sent.

No tokens, application updates, driving commands, track coordinates or processes
are accepted from the service. Each POST requires a fresh UI decision.
"""
from __future__ import annotations
from pathlib import Path
import os, json, hashlib, http.client, re, secrets, time
from urllib.parse import urlsplit

HEX=re.compile('[0-9a-f]{64}')
FIELDS={'schema','group','ms','source','v','throttle','brake'}


def series(values,high):
    return (type(values) is list and len(values)==64 and
            all(type(x) is int and 0<=x<=high for x in values))


def wire(data):
    if not (type(data) is dict and set(data)==FIELDS and type(data.get('schema')) is int and data['schema']==1
            and data['source']=='manual' and isinstance(data['group'],str) and HEX.fullmatch(data['group'])
            and type(data['ms']) is int and 1000<=data['ms']<=86_400_000 and
            series(data['v'],550) and series(data['throttle'],100) and series(data['brake'],100)):
        raise ValueError('只允许提交通过校验的单人手动圈摘要')
    return json.dumps(data,sort_keys=True,separators=(',',':'),allow_nan=False).encode('ascii')


def read(file,limit=8192):
    with Path(file).open('rb') as f:
        raw=f.read(limit+1)
    if len(raw)>limit:
        raise ValueError('数据超出大小限制')
    return json.loads(raw.decode('utf-8-sig'))


def write(file,raw):
    file=Path(file)
    file.parent.mkdir(parents=True,exist_ok=True)
    tmp=file.with_name('.'+secrets.token_hex(14)+'.tmp')
    try:
        with tmp.open('xb') as stream:
            stream.write(raw)
        os.replace(tmp,file)
    finally:
        tmp.unlink(missing_ok=True)


class Vault:
    def __init__(self,folder):
        self.root=Path(folder)
        self.failure=''
        self.learning=False
        self.latest=None
        self.fastest=None
        self.group=None
        self.generation=0
        self.setting=self.root/'learning.json'
        try:
            self.learning=read(self.setting,128)=={'allow':'on'}
        except (OSError,ValueError):
            pass

    def enable(self,enabled):
        self.learning=False
        self.generation+=1
        self.latest=self.fastest=self.group=None
        write(self.setting,b'{"allow":"on"}' if enabled else b'{"allow":"off"}')
        self.learning=bool(enabled)

    def file(self,group):
        if not isinstance(group,str) or not HEX.fullmatch(group):
            raise ValueError('无效分组')
        return self.root/'best'/f'{group}.json'

    def choose(self,group):
        if self.group==group:
            return
        self.latest=self.fastest=self.group=None
        if not self.learning or not group:
            return
        self.group=group
        try:
            lap=read(self.file(group))
            if wire(lap) and lap['group']==group:
                self.fastest=lap
        except (ValueError,OSError,TypeError):
            pass

    def add(self,lap):
        if not self.learning:
            return False
        raw=wire(lap)
        self.choose(lap['group'])
        self.latest=json.loads(raw)
        if not self.fastest or lap['ms']<self.fastest['ms']:
            self.fastest=self.latest
            try:
                write(self.file(lap['group']),raw)
                self.failure=''
            except OSError:
                self.failure='无法保存最佳圈，仅本次运行有效'
            return True
        return False


def configured(folder):
    """Explicit developer setting. No built-in remote host or discovery."""
    cfg=Path(folder)/'community.json'
    if not cfg.exists():
        return None
    try:
        obj=read(cfg,512)
        url=obj['origin']
        origin(url)
        return url
    except (OSError,ValueError,KeyError,TypeError,AttributeError):
        return None


def origin(url):
    if not isinstance(url,str) or len(url)>256 or not re.fullmatch(r'https?://[a-zA-Z0-9.-]+(?::[0-9]+)?',url):
        raise ValueError('服务地址格式不正确')
    parsed=urlsplit(url)
    if not parsed.hostname or parsed.port==0 or (parsed.scheme!='https' and parsed.hostname!='127.0.0.1'):
        raise ValueError('外部服务仅允许 HTTPS')
    return parsed


class Exchange:
    def __init__(self,folder,url):
        self.root=Path(folder)
        self.url=url
        self.target=origin(url)
        self.prefix=hashlib.sha256(url.encode()).hexdigest()[:16]

    def send(self,method,path,body=None):
        cls=http.client.HTTPSConnection if self.target.scheme=='https' else http.client.HTTPConnection
        conn=cls(self.target.hostname,self.target.port,timeout=6.)
        try:
            conn.request(method,path,body,{'Content-Type':'application/json','Accept':'application/json','Connection':'close'})
            res=conn.getresponse()
            raw=res.read(8193)
            if res.status==409:
                raise ValueError('这圈已提交，未重复计入')
            if res.status not in (200,201) or len(raw)>8192 or res.headers.get_content_type()!='application/json':
                raise ValueError('服务未确认请求，请稍后再试')
            result=json.loads(raw)
            if not isinstance(result,dict):
                raise ValueError('服务返回的数据不可用')
            return result
        finally:
            conn.close()

    @property
    def receipts(self):
        return self.root/'receipts'/self.prefix

    def submit(self,body,approval):
        if not isinstance(body,bytes) or approval!=hashlib.sha256(body).hexdigest() or body!=wire(json.loads(body)):
            raise ValueError('提交内容已改变，请重新确认')
        self.receipts.mkdir(exist_ok=True,parents=True)
        result=self.send('POST','/v1/laps',body)
        token=result.get('receipt')
        if not (result.get('accepted') is True and isinstance(token,str) and HEX.fullmatch(token)):
            raise ValueError('没有收到有效撤回凭证')
        name=hashlib.sha256(token.encode()).hexdigest()+'.json'
        saved=dict(receipt=token,ms=json.loads(body)['ms'],at=int(time.time()))
        try:
            write(self.receipts/name,json.dumps(saved).encode())
        except OSError:
            try:
                deleted=self.send('DELETE','/v1/laps/'+token).get('deleted') is True
            except Exception:
                deleted=False
            if not deleted:
                raise ValueError('已提交但未能保存撤回凭证，请自行保存此凭证 '+token)
            raise ValueError('保存凭证失败，已撤回')
        return name

    def sent(self):
        items=[]
        for file in self.receipts.glob('*.json'):
            try:
                data=read(file,512)
                if (HEX.fullmatch(file.stem) and type(data['at']) is int and 0<data['at']<4102444800
                    and type(data['ms']) is int and HEX.fullmatch(data['receipt'])
                    and hashlib.sha256(data['receipt'].encode()).hexdigest()==file.stem):
                    items.append((data['at'],data['ms'],file.name))
            except (KeyError,ValueError,TypeError,OSError):
                pass
        return sorted(items,reverse=True)

    def withdraw(self,name):
        if not re.fullmatch(r'[a-f0-9]{64}\.json',name):
            raise ValueError('无效的撤回凭证')
        path=self.receipts/name
        saved=read(path,512)
        token=saved.get('receipt') if isinstance(saved,dict) else None
        if not isinstance(token,str) or not HEX.fullmatch(token) or hashlib.sha256(token.encode()).hexdigest()+'.json'!=name:
            raise ValueError('撤回凭证已损坏')
        if self.send('DELETE','/v1/laps/'+token).get('deleted') is not True:
            raise ValueError('撤回失败，请保留凭证')
        path.unlink()
        return True

    def reference(self,group):
        if not isinstance(group,str) or not HEX.fullmatch(group):
            raise ValueError('当前圈组不可用')
        r=self.send('GET','/v1/groups/'+group)
        if (set(r)!={'schema','group','count','ms','v','brake'} or r['group']!=group or type(r['schema']) is not int or r['schema']!=1
                or type(r['count']) is not int or not 0<=r['count']<=10**9):
            raise ValueError('参考数据版本错误')
        if r['count']<5:
            if any(r[k] is not None for k in ('ms','v','brake')):
                raise ValueError('样本不足')
        elif not (type(r['ms']) is int and 1000<=r['ms']<=86_400_000 and series(r['v'],550) and series(r['brake'],100)):
            raise ValueError('参考数据未通过校验')
        return r

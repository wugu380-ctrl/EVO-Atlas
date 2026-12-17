"""Local numerical snapshots for offline experiments.

Snapshots are supplied by the caller. The public build cannot generate a
snapshot from a game installation. No map files ship with this project.
"""
from functools import lru_cache
import hashlib, json, os, zipfile
import numpy as np
import trackdata, cardata, eifel
from fleet import DATA, write_json

FORMAT=2
BASE=DATA/'maps'
MANIFEST='active.json'


def stamp(path):
    st=path.stat()
    return [st.st_size, st.st_mtime_ns]


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()


def pack(paths):
    return np.vstack(paths),np.cumsum([0]+[len(p) for p in paths],dtype=np.int64)


def unpack(data,ends):
    if data.ndim!=2 or data.shape[1]!=3 or not np.isfinite(data).all() or ends[0]!=0 or ends[-1]!=len(data) or (np.diff(ends)<2).any():
        raise ValueError('地图坐标索引不完整')
    return [data[i:j] for i,j in zip(ends,ends[1:])]


class Snapshot:
    def __init__(self,file):
        self.track_index={}
        self.lines={}
        self.files={}
        with np.load(file,allow_pickle=False) as z:
            meta=json.loads(z['metadata'].tobytes().decode('utf-8'))
            self.meta=meta
            self.locations=meta.get('locations',{})
            if meta['format']!=FORMAT:
                raise ValueError('本地地图格式已更新，请更换离线数据')
            self.towns=meta['towns']
            for row in meta['tracks']:
                row.update(aliases=set(row['aliases']),names=set(row['names']))
                self.track_index[row['track'],row['layout']]=row
            for i,row in enumerate(meta['lines']):
                pts=z[f'p{i}']
                if pts.ndim!=2 or pts.shape[1] not in (3,5) or len(pts)<16 or not np.isfinite(pts).all():
                    raise ValueError('路线数值校验未通过')
                l,r=pts[:,3:].T if pts.shape[1]==5 else (None,None)
                self.lines[row['track'],row['layout'],row['pit']]=dict(row,xyz=pts[:,:3],left=l,right=r)
            models=[]
            for d in meta['cars']:
                models.append(cardata.Car(**dict(d,presets=tuple(cardata.Preset(**p) for p in d['presets']))))
            ids={c.id:c for c in models}
            self.cars=tuple(models),{k:ids[v] if v is not None else None for k,v in meta['aliases'].items()}
            if not self.lines or not self.cars[0]:
                raise ValueError('本地车型或路线为空')
            if meta['road_count']:
                self.paths=unpack(z['lanes'],z['lane_ends'])
                self.connectors=unpack(z['turns'],z['turn_ends'])
                self.ids=meta['ids']
                if len(self.paths)!=len(self.ids) or len(self.ids)!=meta['road_count']:
                    raise ValueError('车道数量不一致')
        for key,row in self.track_index.items():
            if not row['reason'] and (key+(False,) not in self.lines or (row['pit'] and key+(True,) not in self.lines)):
                raise ValueError('本地布局数据不完整')

    def network(self):
        if not self.meta['road_count']:
            raise ValueError('当前版本没有开放道路缓存')
        return eifel._Network(self.paths, self.ids, self.connectors)


def current(base=BASE):
    try:
        doc=json.loads((base/MANIFEST).read_text(encoding='utf-8'))
        value=doc['sha256']
        if len(value)!=64 or any(c not in '0123456789abcdef' for c in value):
            raise ValueError('本地地图校验码格式异常')
        f=base/(value+'.npz')
        s=stamp(f)
        return _checked(f,value,*s)
    except (KeyError,TypeError,IndexError,zipfile.BadZipFile,EOFError) as e:
        raise ValueError('本地地图校验失败，请更换离线数据') from e


@lru_cache(maxsize=2)
def _checked(f,value,size,modified):
    if digest(f)!=value:
        raise ValueError('本地地图已损坏，请更换离线数据')
    return Snapshot(f)


def publish(payload,base):
    base.mkdir(exist_ok=True,parents=True)
    tmp=base/('building-'+str(os.getpid())+'.tmp')
    try:
        with tmp.open('wb') as stream:
            np.savez_compressed(stream,**payload)
        obj=Snapshot(tmp)
        value=digest(tmp)
        os.replace(tmp,base/(value+'.npz'))
        write_json(base/MANIFEST,{'sha256':value,'created':obj.meta['created'],'format':FORMAT})
        return obj
    finally:
        tmp.unlink(missing_ok=True)


def sync(path=None, progress=print, base=BASE):
    """Keep the historical API, but never open or discover game resources."""
    raise FileNotFoundError('公开版只支持离线数值快照，无法从游戏同步地图。')


def bind(live=False, progress=print, *, base=BASE):
    obj = sync(progress=progress, base=base) if live else current(base)
    trackdata._session_archive = obj
    return obj

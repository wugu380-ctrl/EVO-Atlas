"""Shared, opt-in practice notebook. Only the game-reader thread feeds samples."""
from pathlib import Path
import ctypes as ct
import os, time, threading, json, hashlib, queue
import tkinter as tk
from tkinter import messagebox,filedialog
from contributions import Sampler, group_id
from exchange import Vault, Exchange, configured, wire, write

BG='#0d141e'; CARD='#16212f'; FG='#eff6fa'; DIM='#a4b7ca'; GREEN='#7ce5b9'; AMBER='#ffbc80'; FONT='Microsoft YaHei UI'

def timing(ms):
    return f'{ms//60000}:{ms//1000%60:02}.{ms%1000:03}' if ms else '—'

def other_output():
    if os.name!='nt':
        return False
    k=ct.WinDLL('kernel32',use_last_error=True)
    k.OpenMutexW.argtypes=[ct.c_ulong,ct.c_int,ct.c_wchar_p]
    k.OpenMutexW.restype=ct.c_void_p
    k.CloseHandle.argtypes=[ct.c_void_p]
    h=k.OpenMutexW(0x100000,0,r'Local\EvoPilotActiveOutput')
    if h:
        k.CloseHandle(h)
        return True
    return ct.get_last_error()!=2

class Notebook:
    def __init__(self,folder,folder_config=None):
        self.vault=Vault(folder)
        self.config=Path(folder_config or folder)
        self.sampler=Sampler()
        self.result=None
        self.lock=threading.RLock()
        self.lastcheck=0.
        self.blocked=False
        self.message=''
        self.lookup=None

    @property
    def enabled(self):
        return self.vault.learning

    def reset(self):
        with self.lock:
            self.sampler.reset()
            self.lookup=None

    def enable(self,value):
        with self.lock:
            self.reset()
            self.vault.enable(value)
            self.result=None
            self.message=''

    def step(self,f,main=None,*,assisted=False,check_output=True):
        with self.lock:
            if not self.enabled or assisted or not f or not f.get('live') or f.get('online'):
                self.reset()
                return
            if check_output and time.monotonic()>=self.lastcheck:
                self.blocked=other_output()
                self.lastcheck=time.monotonic()+.05
            if self.blocked:
                self.reset()
                self.message='检测到辅助输出，本圈不学习'
                return
            signature=(f.get('game_version'),f.get('car'),f.get('track'),f.get('layout'),
                       f.get('rain'),bool(f.get('wiper')),main)
            if signature!=self.lookup:
                self.lookup=signature
                self.vault.choose(group_id(f,main))
            lap=self.sampler.feed(f,main,assisted=False)
            self.message='正在采集手动圈' if self.sampler._lap is not None else '等待完整有效手动圈'
            if lap:
                self.vault.add(lap)
            return lap

def button(parent,text,cmd,main=False):
    return tk.Button(parent,text=text,command=cmd,font=(FONT,10,'bold'),fg=BG if main else FG,bg=GREEN if main else '#273a50',
        activeforeground=BG,activebackground='#a6edcb',disabledforeground='#8290a0',bd=0,padx=13,pady=7,cursor='hand2')

def consent(root,notebook,extended=False):
    on=not notebook.enabled
    if on:
        details='同时会保留最佳手动走线的三维坐标，用于下次在本机匹配。' if extended else '坐标只在内存中用于连续性检查，摘要不含坐标。'
        if not messagebox.askokcancel('开启本地学习？',
            '只采集今后的单人练习有效手动圈，按车型和布局保存最快圈的 64 段速度、油门、刹车及圈时。'+details+
            '\n\n不会读取旧存档或上传。关闭后停止采集，已有记录保留在本机。',parent=root):
            return
    try:
        notebook.enable(on)
    except OSError:
        messagebox.showerror('保存失败','当前目录不可写，本次已关闭学习。请检查本地设置文件。',parent=root)

class Desk:
    def __init__(self,root,notebook):
        self.n=notebook
        self.v=notebook.vault
        self.busy=False
        self.reply=queue.SimpleQueue()
        self.report=None
        self.closed=False
        self.api=None
        where=configured(notebook.config)
        if where:
            self.api=Exchange(self.v.root,where)
        t=self.win=tk.Toplevel(root)
        t.title('Atlas   /   单人圈数据')
        t.configure(bg=BG)
        t.protocol('WM_DELETE_WINDOW',self.close)
        outer=tk.Frame(t,bg=BG)
        outer.pack(padx=20,pady=15,expand=True,fill='both')
        def lab(text,fg=FG,size=10):
            l=tk.Label(outer,text=text,font=(FONT,size),fg=fg,bg=BG,anchor='w',justify='left',wraplength=624)
            l.pack(fill='x',pady=3)
            return l
        lab('圈速笔记     /     64 个分段',GREEN,15)
        lab('只有你确认的这一圈会发送。摘要不含坐标、游戏账号、视频或设备标识。分组哈希与圈速仍有被关联的可能。',DIM)
        self.data_label=lab('')
        opts=tk.Frame(outer,bg=BG)
        opts.pack(fill='x',pady=6)
        self.which=tk.StringVar(value='best')
        for name,key in [('本机最佳','best'),('本次最近一圈','latest')]:
            tk.Radiobutton(opts,variable=self.which,value=key,text=name,font=(FONT,10),bg=BG,fg=FG,
                selectcolor=CARD,activebackground=BG,activeforeground=GREEN,command=self.reopen).pack(side='left')
        button(opts,'刷新预览',self.reopen).pack(side='right')
        self.raw=tk.Text(outer,bg=CARD,fg=FG,insertbackground=FG,font=('Consolas',10),height=10,width=76,
                         wrap='char',relief='flat',padx=10,pady=10)
        self.raw.pack(fill='both',expand=True)
        self.site=lab('',AMBER)
        row=tk.Frame(outer,bg=BG)
        row.pack(fill='x',pady=6)
        self.buttons=[]
        for text,cmd in [('提交预览',self.submit),('查社区参考',self.query),('撤回记录',self.history),('本机联调',self.local),('导出摘要',self.export)]:
            b=button(row,text,cmd)
            b.pack(side='left',padx=(0,6))
            self.buttons.append(b)
        self.status=lab('默认离线。测试服务需另行启动。',DIM)
        self.chart=tk.Canvas(outer,height=86,width=610,highlightthickness=0,bg=CARD)
        self.chart.pack(fill='x',pady=(4,2))
        self.legend=lab('绿色为本机分段速度。',DIM,9)
        self.reopen()
        self.pump()

    def close(self):
        self.closed=True
        self.win.destroy()

    def local(self):
        if not self.api:
            self.api=Exchange(self.v.root,'http://127.0.0.1:8765')
            self.status.config(text='仅本窗口连接本机测试服务，尚未发送。')
        else:
            self.api=None
            self.status.config(text='已断开，本地数据保留。')
        self.reopen()

    def reopen(self):
        self.report=None
        record=self.v.fastest if self.which.get()=='best' else self.v.latest
        self.snapshot=wire(record) if record and self.v.learning else None
        self.data_label.config(text=('已选圈时    '+timing(record['ms'])+'      ·      以下是将要发送的全部字段') if self.snapshot else '没有符合条件的圈。请先开启本地学习并连续通过两次计时线。')
        self.raw.config(state='normal')
        self.raw.delete('1.0','end')
        self.raw.insert('1.0',self.snapshot.decode() if self.snapshot else '—')
        self.raw.config(state='disabled')
        self.site.config(text=('服务地址    '+self.api.url if self.api else '离线    ·    未配置远程服务'))
        self.buttons[3].config(text='断开服务' if self.api else '本机联调')
        self.draw()
        self.update()

    def draw(self):
        self.chart.delete('all')
        if not self.snapshot:
            return
        local=json.loads(self.snapshot)['v']
        other=self.report and self.report.get('v')
        top=max(local+(other or [])+[10])
        for row,color in [(local,GREEN),(other,AMBER)]:
            if row:
                pts=[a for i,y in enumerate(row) for a in (8+9.35*i,79-70*y/top)]
                self.chart.create_line(*pts,fill=color,width=2)
        self.legend.config(text='分段速度  km/h    绿色为本机'+('    橙色为社区中位数' if other else ''))

    def update(self):
        for i,b in enumerate(self.buttons):
            allowed=(i==3 or i==4 and self.snapshot and self.v.learning or self.api and (i==2 or self.snapshot and self.v.learning))
            b.configure(state='normal' if allowed and not self.busy else 'disabled')

    def export(self):
        raw=self.snapshot
        if not raw or not self.v.learning:
            return
        path=filedialog.asksaveasfilename(parent=self.win,title='导出所选手动圈的 64 段摘要',defaultextension='.json',
                initialfile='Atlas-'+hashlib.sha256(raw).hexdigest()[:12]+'.json',filetypes=[('Atlas JSON','*.json')])
        if path and raw==self.snapshot and self.v.learning:
            try:
                if Path(path).suffix.casefold()!='.json':
                    raise ValueError
                write(Path(path),raw)
                self.status.config(text='摘要已保存到本机，未上传。')
            except (OSError,ValueError):
                self.status.config(text='保存失败，请选取可写的 JSON 文件。')

    def async_call(self,fn,done):
        if self.busy:
            return
        self.busy=True
        self.update()
        self.status.config(text='等待服务确认…')
        def task():
            try:
                self.reply.put((done,fn()))
            except ValueError as e:
                self.reply.put((None,str(e)[:160]))
            except Exception:
                self.reply.put((None,'服务未确认。请查看网络和服务状态，不会自动重试。'))
        threading.Thread(target=task,daemon=True).start()

    def pump(self):
        if self.closed:
            return
        if not self.reply.empty():
            cb,value=self.reply.get()
            self.busy=False
            self.update()
            if cb:
                cb(value)
            else:
                self.status.config(text=value)
        if self.snapshot and not self.v.learning and not self.busy:
            self.reopen()
        self.win.after(125,self.pump)

    def submit(self):
        raw=self.snapshot
        api=self.api
        if not raw or not self.v.learning or not api:
            return
        digest=hashlib.sha256(raw).hexdigest()
        if not messagebox.askyesno('仅提交这一圈？',
            f'我确认这是自己的有效手动圈，同意将以上分段遥测提交到 {api.url} 用于社区统计与离线模型训练。\n\n服务会收到网络连接信息。可在本机凭收据撤回，已下载的统计与已生成的模型无法随之收回。',
            parent=self.win,default='no'):
            return
        if raw==self.snapshot and self.v.learning and self.api is api:
            self.async_call(lambda:api.submit(raw,digest),lambda _ :self.status.config(text='已提交。撤回凭证已保存在本机。'))

    def query(self):
        if not self.api or not self.snapshot or not self.v.learning:
            return
        group=json.loads(self.snapshot)['group']
        api=self.api
        if not messagebox.askokcancel('查询社区参考',f'只向 {api.url} 发送当前分组哈希，不发送圈速或轨迹。',parent=self.win):
            return
        def done(reply):
            if not self.snapshot or group!=json.loads(self.snapshot)['group']:
                return
            self.report=reply
            msg=f"社区中位圈时 {timing(reply['ms'])}" if reply['ms'] else '尚未达到五份不同样本'
            self.status.config(text=f"已收录 {reply['count']} 圈    ·    {msg}")
            self.draw()
        self.async_call(lambda:api.reference(group),done)

    def history(self):
        api=self.api
        if not api:
            return
        values=api.sent()
        if not values:
            self.status.config(text='该服务没有保存在本机的提交凭证。')
            return
        child=tk.Toplevel(self.win)
        child.title('选择要撤回的记录')
        items=tk.Listbox(child,width=47,height=7,font=(FONT,10))
        items.pack(fill='both',expand=True,pady=8,padx=10)
        for stamp,ms,name in values:
            items.insert('end',time.strftime('%Y-%m-%d %H:%M:%S',time.localtime(stamp))+'    '+timing(ms))
        def remove():
            if not items.curselection() or self.busy or api is not self.api:
                return
            name=values[items.curselection()[0]][2]
            if messagebox.askyesno('撤回','删除服务中的这份样本？本机最佳圈不受影响。',parent=child,default='no'):
                child.destroy()
                self.async_call(lambda:api.withdraw(name),lambda _ :self.status.config(text='已撤回。再次查询可查看更新后的统计。'))
        button(child,'撤回选中圈',remove).pack(pady=6)

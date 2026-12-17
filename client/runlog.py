"""Same units for measured and explicitly simulated records."""
import time
HEADER=('time,packet,x,y,z,yaw,speed,gear,rpm,steer,gas,brake,s,error,target,cmd_steer,cmd_gas,cmd_brake,confirmed,'
        'source,mode,elapsed_s,offset,gap_m,tyres_out,slip,edge_m,wet,ttc_s,rear_gap_m\n')


def row(f,driver,pose,cmd,elapsed,real=False,confirmed=None):
    r=driver.race
    path=driver.path
    mode='road' if path.road else 'pit' if path.pit else 'race' if f.get('traffic') else 'track'
    edge=None
    if path.width is not None:
        left,right=path.width[pose.index]
        edge=min(left+pose.error,right-pose.error)
    vals=[time.time() if real else elapsed,*(f.get(k) for k in 'packet x y z yaw speed gear rpm steer gas brake'.split()),
          pose.s,pose.error,cmd.target,cmd.steer,cmd.gas,cmd.brake,None if confirmed is None else int(confirmed),
          'evo' if real else 'sim',mode,elapsed,r.offset if r else 0,r.gap if r else None,
          f.get('tyres_out'),f.get('slip'),edge,int(driver.wet),getattr(r,'ttc',None),getattr(r,'rear_gap',None)]
    return ','.join('' if v is None else v if isinstance(v,str) else str(round(v,6)) for v in vals)+'\n'

"""Local image sectors and optional telemetry sectors. An empty sector is not clearance."""
import math
import numpy as np
from risk_model import predict


def shell(box,w,h):
    label,score,x,y,r,b=box
    # A very specific failure mode of a general-purpose COCO detector in a cockpit.
    return (label=='motorcycle' and .30<=score<.52 and
            0<=x<=w*.022 and 0<=y<=h*.026 and w*.98<=r<=w and h*.975<=b<=h)


def cockpit(image):
    """Require a dark A pillar and dash distinct from a visible windshield."""
    h,w=image.shape[:2]
    def brightness(x,y,r,b):
        return float(np.median(image[round(h*y):round(h*b):3,round(w*x):round(w*r):3]))
    pane=brightness(.36,.35,.66,.54)
    pillar=brightness(.252,.37,.277,.61)
    dash=brightness(.445,.63,.55,.78)
    return pane>=55 and max(pillar,dash)<min(72.,.52*pane)


def outside_windshield(box):
    """A clipped lower corner beyond the A pillar stays in the side display."""
    return (box.top>.55 and box.bottom>=.975 and
            ((box.left<.016 and box.right<.25) or (box.right>.984 and box.left>.75)))


def verify_view(detector,image,boxes):
    """Re-detect the windshield independently. Never discard a car or an ordinary bike."""
    h,w=image.shape[:2]
    cabin=cockpit(image)
    def interior(box):
        label,score,x,y,r,b=box
        # Motion exposes pillars, roof and dash together. Require all four frame
        # edges and a separate windshield pass before discarding this shell.
        whole=(label in ('car','motorcycle') and score<.68 and
               0<=x<=w*.036 and 0<=y<=h*.14 and w*.965<=r<=w and h*.97<=b<=h)
        dash=(label=='car' and score<.52 and y>=h*.55 and b>=h*.97 and r-x>w*.64)
        return cabin and (whole or dash)
    if not any(shell(b,w,h) or interior(b) for b in boxes):
        return tuple(boxes)
    x,y=int(w*.30),int(h*.32)
    roi=image[y:int(h*(.596 if cabin else .73)),x:int(w*.735)]
    if roi.size==0 or np.std(roi[::6,::6])<12:
        return tuple(boxes)
    local=detector.detect(roi)
    # Keep even a very large second detection: close vehicles can extend outside the crop.
    result=[b for b in boxes if not (shell(b,w,h) or interior(b))]
    for label,score,x1,y1,x2,y2 in local:
        if not 0<=x1<x2<=roi.shape[1] or not 0<=y1<y2<=roi.shape[0]:
            return tuple(boxes)
        a,b,c,d=x+x1,y+y1,x+x2,y+y2
        if any(max(0,min(c,r)-max(a,l))*max(0,min(d,v)-max(b,u)) >
                .60*(c-a)*(d-b) and r-l>=c-a for _,_,l,u,r,v in result):
            continue
        result.append((label,score,a,b,c,d))
    return tuple(result)


def mirror_view(detector,image):
    """Only the standard 16:9 top-center virtual mirror. Never an input to front braking."""
    h,w=image.shape[:2]
    if abs(w/h-16/9)>.035:
        return None
    left,right=round(.33125*w),round(.66875*w)
    end=round(.15*h)
    if end<45:
        return None
    gray=image[:end+4].astype(np.float32).mean(axis=2)
    # Require all three borders of an inset live image. Otherwise report unknown.
    if min(np.mean(abs(gray[2:end-2,x+2]-gray[2:end-2,x-2])>18)
           for x in (left,right))<.38:
        return None
    if np.mean(abs(gray[end-2,left:right]-gray[end+2,left:right])>18)<.42:
        return None
    crop=image[:end,left:right]
    if crop.std()<12:
        return None
    return sum(1 for _,score,x,y,r,b in detector.detect(crop)
               if score>=.42 and 0<=x<r<=right-left and 0<=y<b<=end and b-y>=8)


def sectors(tracks):
    left=center=right=0
    score=0.
    for history in tracks:
        box=history[-1]
        if box.right<.38:
            left+=1
        elif box.left>.62:
            right+=1
        else:
            center+=1
        score=max(score,predict([(b.at,b.center,b.bottom,b.right-b.left) for b in history]))
    return (left,center,right),score


def relative(frame):
    """Nearest tracked vehicle in each sector in metres, or None if unavailable."""
    if not frame.get('traffic') or frame.get('online') is not False:
        return None
    try:
        result={}
        yaw=frame['yaw']
        for car in frame['opponents']:
            if not 0<=car['age']<=.25:
                return None
            dx,dy,dz=(car[k]-frame[k] for k in 'xyz')
            if not all(map(math.isfinite,(dx,dy,dz,yaw))):
                return None
            if abs(dy)>3.5 or math.hypot(dx,dz)>120:
                continue
            ahead=dz*math.cos(yaw)-dx*math.sin(yaw)
            right=dx*math.cos(yaw)+dz*math.sin(yaw)
            direction=('前' if ahead>=0 else '后') if abs(ahead)>=abs(right) else ('右' if right>0 else '左')
            result[direction]=min(result.get(direction,math.inf),math.hypot(dx,dz))
        return '  '.join(f'{side} {result[side]:.0f}m' for side in '前后左右' if side in result) or None
    except (TypeError,KeyError,ValueError,OverflowError):
        return None

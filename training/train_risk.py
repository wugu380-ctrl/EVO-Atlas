"""Rebuild the optional warning score from synthetic physics, offline.

    python training/train_risk.py
    python training/train_risk.py --verify

One independently drawn vehicle trajectory per example. Never split windows
from the same encounter across datasets. No recorded telemetry or player data.
"""
import argparse
import json
import os
from pathlib import Path
import sys

if __name__=='__main__':
    for variable in ('OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','OMP_NUM_THREADS'):
        os.environ[variable] = '1'
import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'client'))
import risk_model as model


SEED = 161031
THRESHOLD = .80
COMMON = ('closing','cut_in','parallel','cruise','pulling_away','cut_out','braking')
NOVEL = ('braking_merge','oncoming_curve','wide_parallel')


def generate(kind,n,rng):
    """Draw relative motion in metres and seconds, then project through a pinhole camera."""
    def uniform(lo,hi):
        return rng.uniform(lo,hi,n)

    # x is lateral center separation, z is bumper gap. Positive u closes the gap.
    z = uniform(7.,49.)
    x = uniform(.05,.85)
    u = uniform(1.,17.)
    vx = uniform(-.24,.24)
    accel = uniform(-.6,.6)
    ax = uniform(-.18,.18)
    fov = uniform(58.,88.)
    if kind=='closing':
        u = uniform(6.,23.)
    elif kind=='cut_in':
        x, vx, z, u = uniform(2.3,5.1), uniform(-3.7,-1.1), uniform(7.,32.), uniform(-2.,13.)
    elif kind=='parallel':
        x, u = uniform(3.1,5.), uniform(-5.,20.)
    elif kind=='cruise':
        u, z = uniform(-.7,.7), uniform(6.,39.)
    elif kind=='pulling_away':
        u = uniform(-13.,-2.)
    elif kind=='cut_out':
        x, vx = uniform(.3,2.3), uniform(1.1,3.7)
    elif kind=='braking':
        u, accel = uniform(3.,13.), uniform(2.,6.)
    elif kind=='braking_merge':
        x, vx, z = uniform(2.3,4.9), uniform(-3.9,-1.3), uniform(8.,35.)
        u, accel, ax = uniform(2.,11.), uniform(1.5,5.5), uniform(-.7,.3)
    elif kind=='oncoming_curve':
        x, vx, z = uniform(.1,4.8), uniform(-1.,1.), uniform(19.,64.)
        u, ax = uniform(18.,36.), uniform(-.8,.8)
    elif kind=='wide_parallel':
        x, u, fov = uniform(3.2,4.5), uniform(-6.,17.), uniform(90.,104.)
    else:
        raise ValueError(kind)

    width = uniform(1.62,2.1)
    # Label solely from the true future trajectory, before applying camera noise.
    # A crossing vehicle needs extra headway when it enters the player's corridor.
    overlap = .5*(width+1.85)+.18
    entering = (x>overlap) & (vx<-.7)
    hazard = np.zeros(n,dtype=bool)
    for t in np.linspace(0.,1.2,25):
        future_x = x+vx*t+.5*ax*t*t
        future_z = z-u*t-.5*accel*t*t
        buffer = 4.+.72*np.maximum(0.,u+accel*t)+7.*entering
        hazard |= (np.abs(future_x)<=overlap) & (future_z>=-4.) & (future_z<=buffer)

    side = rng.choice([-1.,1.],n)
    focal = .5/np.tan(np.deg2rad(fov)/2.)
    camera = uniform(1.25,3.8)
    height = uniform(1.04,2.12)
    aspect = uniform(1.55,2.15)
    horizon = uniform(.405,.48)
    noise = uniform(.00045,.0024)
    width_noise = uniform(.004,.022)
    d1,d2 = uniform(.068,.132),uniform(.068,.132)
    frames = []
    valid = np.ones(n,dtype=bool)
    for t in (-d1-d2,-d2,np.zeros(n)):
        depth = z-u*t-.5*accel*t*t+camera
        cx = .5 + side*focal*(x+vx*t+.5*ax*t*t)/depth + rng.normal(size=n)*noise
        bottom = horizon+height*focal*aspect/depth + rng.normal(size=n)*noise*1.4
        apparent = focal*width/depth*(1.+rng.normal(size=n)*width_noise) + rng.normal(size=n)*noise*.24
        valid &= (cx>=apparent*.5)&(cx<=1.-apparent*.5)&(bottom<=1.)&(apparent>=.016)
        frames.append(np.column_stack((t+1.,cx,bottom,apparent)))
    # Only boxes that can be associated in the existing three-frame tracker.
    for first,last in zip(frames,frames[1:]):
        dt = last[:,0]-first[:,0]
        valid &= np.abs(last[:,1]-first[:,1])<.022+.42*dt
        valid &= np.abs(last[:,2]-first[:,2])<.045+.35*dt
        valid &= np.abs(np.log(last[:,3]/first[:,3]))<.53
    return np.stack(frames,axis=1)[valid],hazard[valid]


def dataset(split,per_kind,seed=SEED):
    groups = NOVEL if split=='novel' else COMMON
    partition = {'train':1,'test':2,'novel':3}[split]
    X,Y,K = [],[],[]
    for index,kind in enumerate(groups):
        rng = np.random.default_rng([seed,partition,index])
        frames, labels = generate(kind,per_kind,rng)
        # Convert once to builtin floats, so inference uses exactly the same transform.
        X.extend(model.features(row) for row in frames.tolist())
        Y.extend(labels)
        K.extend([kind]*len(labels))
    return np.asarray(X,dtype=float),np.asarray(Y,dtype=float),np.asarray(K)


def fit(x,y):
    """Ridge logistic regression. Newton steps, unregularized intercept."""
    a = np.column_stack((np.ones(len(y)),x))
    beta = np.zeros(a.shape[1])
    ridge = np.eye(a.shape[1])*max(1.,len(y)*.0002)
    ridge[0,0] = 0.
    for _ in range(32):
        p = 1./(1.+np.exp(-np.clip(a@beta,-40.,40.)))
        gradient = a.T@(p-y)+ridge@beta
        hessian = a.T@(a*(p*(1.-p))[:,None])+ridge
        delta = np.linalg.solve(hessian,gradient)
        beta -= delta
        if np.max(np.abs(delta))<1e-9:
            break
    return beta


def train(per_kind=6500):
    x,y,_ = dataset('train',per_kind)
    coefficients = np.round(fit(x,y),10).tolist()
    doc = dict(format=model.FORMAT,source='synthetic',features=list(model.NAMES),
               bias=coefficients[0],weights=coefficients[1:],threshold=THRESHOLD,
               training=dict(seed=SEED,draws_per_family=per_kind,scenes=len(y),
                             families=list(COMMON),future_seconds=1.2))
    model.parameters(doc)
    return doc


def metrics(y,score,threshold=THRESHOLD):
    y = y.astype(bool)
    flag = score>=threshold
    tp = int(np.sum(flag&y))
    fp = int(np.sum(flag&~y))
    positives = int(y.sum())
    negatives = len(y)-positives
    # AUC by pair counting with half weight for tied scores.
    negative_scores = np.sort(score[~y])
    left = np.searchsorted(negative_scores,score[y],side='left')
    right = np.searchsorted(negative_scores,score[y],side='right')
    auc = float(np.sum(left+right)/max(1,2*positives*negatives))
    return dict(n=len(y),positive=positives,tp=tp,fp=fp,
                precision=round(tp/max(1,tp+fp),4) if tp+fp else None,
                recall=round(tp/positives,4) if positives else None,
                fpr=round(fp/negatives,4) if negatives else None,
                auc=round(auc,4) if positives and negatives else None)


def evaluate(doc,split,per_kind=1800):
    x,y,k = dataset(split,per_kind)
    bias,weights = model.parameters(doc)
    scores = 1./(1.+np.exp(-np.clip(bias+x@weights,-40.,40.)))
    all_scores = metrics(y,scores)
    print(split,all_scores)
    for kind in np.unique(k):
        mask = k==kind
        print(' ',kind,metrics(y[mask],scores[mask]))
    return all_scores


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--verify',action='store_true',help='evaluate saved model without retraining or writing')
    args = parser.parse_args()
    if args.verify:
        doc = json.loads(model.MODEL.read_text(encoding='utf-8'))
    else:
        doc = train()
        model.MODEL.write_text(json.dumps(doc,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print('Synthetic scenes only. Warning threshold:',THRESHOLD,'training:',doc['training'])
    for name in ('test','novel'):
        evaluate(doc,name)


if __name__=='__main__':
    main()

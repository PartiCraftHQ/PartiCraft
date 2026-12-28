"""Abaqus-style concrete damaged plasticity, tensor order xx yy zz xy xz yz."""
from functools import lru_cache
import math

import numpy as np
from unified_mpm_sdk import ConstitutiveOutput, ConstitutivePlugin, HistoryVar, UDFCutbackError

_DEFAULTS = dict(fc_pa=30e6, ft_pa=3e6, dilation_angle_deg=30., eccentricity=.1,
                 fb0_fc0=1.16, kc=2/3, tension_recovery=0., compression_recovery=1.,
                 residual_stiffness=1e-4, viscosity=0.)
_I = np.array([1., 1., 1., 0., 0., 0.])
_IDX = [[0, 3, 4], [3, 1, 5], [4, 5, 2]]


def _curve(table, E):
    x, s, d = np.asarray(table, dtype=float)
    if (x.ndim != 1 or len(x) < 2 or not np.isfinite([x, s, d]).all() or
            abs(x[0]) > 32*np.finfo(float).eps or np.any(np.diff(x) <= 0) or np.any(s <= 0)
            or abs(d[0]) > 32*np.finfo(float).eps or np.any(np.diff(d) < 0) or np.any(d >= 1)):
        raise ValueError("Expected increasing strain and nondecreasing damage from zero, d < 1 and positive strength")
    effective = s/(1-d)
    plastic = x - d*effective/E
    if plastic[0] < -512*np.finfo(float).eps or np.any(np.diff(np.maximum(plastic, 0)) <= 0):
        raise ValueError("Converted plastic strain must be nonnegative and strictly increasing")
    return np.column_stack((np.maximum(plastic, 0), effective, d))


@lru_cache(32)
def _material(E, nu, values, tension, compression):
    fc, ft, angle, ecc, fb, kc, wt, wc, floor, _ = values
    # Default abscissae scale with the elastic limit. Explicit strains are absolute.
    T = _curve(tension or ((0, ft/E, 4*ft/E, 12*ft/E), (ft, .8*ft, .4*ft, .1*ft), (0,.15,.55,.9)), E)
    C = _curve(compression or ((0, .8*fc/E, 2*fc/E, 4*fc/E), (fc,1.2*fc,14*fc/15,.4*fc), (0,.05,.25,.65)), E)
    S = max(T[0, 1], C[0, 1])
    psi = math.tan(math.radians(angle))
    coeff = (1/(1+nu), 1/(3-6*nu), psi, ecc*psi*T[0,1]/S, (fb-1)/(2*fb-1),
             3*(1-kc)/(2*kc-1), wt, wc, floor)
    return S, coeff, T/[S/E,S,1], C/[S/E,S,1]


def _lookup(table, k):
    i = max(0, table[:, 0].searchsorted(k, side="right")-1)
    x, y, d = table[i]
    if i == len(table)-1:
        return y, d, 0., 0.
    dx, dy, dd = table[i+1] - table[i]
    return y+(k-x)*dy/dx, d+(k-x)*dd/dx, dy/dx, dd/dx


def _weight(s):
    total = np.abs(s).sum()
    return np.maximum(s, 0).sum()/total if total else .5


def _dr(s, r):
    return np.where(s > 0, 1-r, r)/np.abs(s).sum() if np.any(s) else np.zeros(3)


# Nine Newton unknowns: six effective stresses, two kappas and the multiplier.
# Eliminate the six stress equations exactly with radial factor t = q/q_trial.
# z = lambda/(S/E) = (1-t)*hypot(q_trial, smoothing/t)/(3G/E).
def _solve(system, k0):
    t, k = 1., k0
    for it in range(24):
        f, target, J = system(t, k, True)
        if it == 0 and f <= 1e-11:
            return t
        r = np.r_[f, k-target]
        if np.max(abs(r)) < 1e-12:
            return t
        try:
            steps = (np.linalg.solve(J, -r),)
        except np.linalg.LinAlgError:
            steps = ()
        for step in (*steps, -(J.T @ r)/np.maximum((J*J).sum(0), 1e-30)):
            for j in range(12):
                dt, da, db = step * 2.**-j
                u, v = min(1., t+dt), np.maximum(k0, k+[da, db])
                if u > 0:
                    g, b = system(u, v)
                    if g*g + (v-b)@(v-b) < r@r:
                        t, k = u, v
                        break
            else:
                continue
            break
        else:
            break
    # Good Broyden on the scalar Schur complement is the secant update.
    lo, hi, t, prev, last = 0., 1., 1., 1., 0.
    for i in range(90):
        f, _ = system(t, None)
        if abs(f) < 1e-12:
            return t
        if f > 0:
            hi = t
        else:
            lo = t
        u = t - f*(t-prev)/(f-last) if f != last else t
        prev, last, t = t, f, u if lo < u < hi and i % 3 else (lo+hi)/2
    raise UDFCutbackError("CDP return did not converge")


def _point(tr, k0, h, coeff, T, C, t=None):
    g, K, psi, a, alpha, gamma, wt, wc, floor = coeff
    if t == 1 and not k0.any():
        return g*np.eye(6)+(K-g/3)*np.outer(_I, _I)
    e, V = np.linalg.eigh(tr[_IDX])
    m, d = e.mean(), e-e.mean()
    q = math.sqrt(1.5*(d@d))

    def system(t, k, jac=False, linear=False):
        L = math.hypot(q, a/t)
        z = (1-t)*L/(1.5*g)
        s = m - K*psi*z + t*d
        r = _weight(s)
        p = (1-t)*d/g + z*psi/3
        pt, pc = max(p[2], 0), max(-p[0], 0)
        target = k0 + [r*pt, (1-r)*pc]
        kt, kc = target if k is None else k
        ft, _, ht, _ = _lookup(T, kt)
        fc, _, hc, _ = _lookup(C, kc)
        b = (1-alpha)*fc/ft - (1+alpha) if s[2] > 0 else gamma
        f = t*q + alpha*s.sum() + b*s[2] - (1-alpha)*fc
        if not jac:
            return f, target
        # Differentiate first w.r.t. t, then the three principal strains on demand.
        dt = np.array([1., 0., 0., 0.]) if linear else np.ones(1)
        dd = np.column_stack((np.zeros(3), g*(np.eye(3)-1/3))) if linear else np.zeros((3, 1))
        dq = 1.5*d@dd/q if q else 0.
        dz = ((1-t)*(q*dq - (a/t)**2*dt/t)/(L or 1.) - L*dt)/(1.5*g)
        ds = K*(1-dt-psi*dz) + np.outer(d, dt) + t*dd
        dr = _dr(s, r)@ds
        dp = ((1-t)*dd - np.outer(d, dt))/g + psi*dz/3
        dk = np.array([pt*dr+r*dp[2], -pc*dr-(1-r)*dp[0]*(pc>0)])
        df = q*dt + t*dq + alpha*ds.sum(0) + b*ds[2]
        w = max(s[2], 0)/ft
        c = (1-alpha)*np.array([-w*fc*ht/ft, (w-1)*hc])
        if linear:
            return df+c@dk, dz, dk
        return f, target, np.array([[df[0], *c], [-dk[0,0], 1, 0], [-dk[1,0], 0, 1]])

    tangent = t is not None
    if not tangent:
        t = _solve(system, k0)
        if t == 1 and not k0.any():
            return tr, np.zeros(5), t
    _, k = system(t, None)
    kt, kc = k0 + h*(k-k0)
    _, dt, _, ht = _lookup(T, kt)
    _, dc, _, hc = _lookup(C, kc)
    z = (1-t)*math.hypot(q, a/t)/(1.5*g)
    v = 1-h*(1-t)
    mean = m-h*K*psi*z
    s = mean+v*d
    r = _weight(s)
    A, B = 1-(1-wt*r)*dc, 1-(1-wc*(1-r))*dt
    scale = max(floor, A*B)
    eff = mean*_I + v*(tr-m*_I)
    if not tangent:
        return scale*eff, [kt, kc, dt, dc, 1-scale], t
    if t < 1:
        df, dz, dk = system(t, k, True, True)
        du = -df[1:]/df[0]
        dl, (dkt, dkc) = dz[1:]+dz[0]*du, dk[:,1:]+np.outer(dk[:,0], du)
    else:
        du = dl = dkt = dkc = np.zeros(3)
    ds = g*v*(np.eye(3)-1/3) + K*(1-h*psi*dl) + h*np.outer(d, du)
    dr = _dr(s, r)@ds
    da = (wt*dc*B-wc*dt*A)*dr - h*(B*(1-wt*r)*hc*dkc + A*(1-wc*(1-r))*ht*dkt)
    P = np.vstack((V**2, math.sqrt(2)*V[[0,0,1]]*V[[1,2,2]]))
    shear = scale*g*v
    normal = scale*ds + np.outer(s, da)*(A*B > floor)
    return shear*np.eye(6) + P@(normal-shear*np.eye(3))@P.T


def _cpu(de, old, hn, mat, E, h):
    S, coeff, T, C = mat
    g, K, _, _, _, _, wt, wc, floor = coeff
    r = np.array([_weight(e) for e in np.linalg.eigvalsh(old[:, _IDX])])
    scale = np.maximum(floor, (1-(1-wt*r)*hn[:,3])*(1-(1-wc*(1-r))*hn[:,2]))
    tr = old/(S*scale[:,None]) + E/S*(g*de+(K-g/3)*de[:,:3].sum(1)[:,None]*_I)
    k0 = hn[:,:2]*(E/S)
    stress, hist, roots = np.empty_like(tr), np.empty_like(hn), np.empty(len(tr))
    for i in range(len(tr)):
        stress[i], hist[i], roots[i] = _point(tr[i], k0[i], h, coeff, T, C)
    hist[:,:2] *= S/E

    def tangent():
        return E*np.asarray([_point(x, k, h, coeff, T, C, t)
                             for x, k, t in zip(tr, k0, roots)]).reshape(-1,6,6)

    return S*stress, hist, tangent


_CUDA = r"""
#define D __device__ __forceinline__
struct V {
    double x,y,z;
    D V(double a=0):x(a),y(a),z(a){}
    D V(double a,double b,double c):x(a),y(b),z(c){}
    D V operator+(V b) const {return {x+b.x,y+b.y,z+b.z};}
    D V operator-(V b) const {return {x-b.x,y-b.y,z-b.z};}
    D V operator*(double a) const {return {x*a,y*a,z*a};}
    D double dot(V b) const {return x*b.x+y*b.y+z*b.z;}
    D double sum() const {return x+y+z;}
};
D double weight(V s, V *grad=nullptr){
    double n=fabs(s.x)+fabs(s.y)+fabs(s.z), r=n?(fmax(0.,s.x)+fmax(0.,s.y)+fmax(0.,s.z))/n:.5;
    if(grad) *grad=n?V(s.x>0?1-r:r,s.y>0?1-r:r,s.z>0?1-r:r)*(1/n):V();
    return r;
}
template<bool vectors> D V spectrum(const double *s, double U[3][3]){
    double a[3][3]={{s[0],s[3],s[4]},{s[3],s[1],s[5]},{s[4],s[5],s[2]}};
    if(vectors) for(int i=0;i<3;i++) for(int j=0;j<3;j++) U[i][j]=(i==j);
    for(int sweep=0;sweep<6;sweep++){
        #pragma unroll
        for(int i=0;i<3;i++){
            int j=(i+1)%3,k=(i+2)%3;
            double b=a[i][j]; if(!b) continue;
            double v=(a[j][j]-a[i][i])/(2*b), t=copysign(1.,v)/(fabs(v)+sqrt(1+v*v));
            double c=rsqrt(1+t*t), u=t*c, x=a[k][i], y=a[k][j];
            a[i][i]-=t*b; a[j][j]+=t*b; a[i][j]=a[j][i]=0;
            a[i][k]=a[k][i]=c*x-u*y; a[j][k]=a[k][j]=u*x+c*y;
            if(vectors) for(int l=0;l<3;l++){
                x=U[l][i]; y=U[l][j]; U[l][i]=c*x-u*y; U[l][j]=u*x+c*y;
            }
        }
    }
    #pragma unroll
    for(int l=0;l<3;l++){
        int i=l%2,j=i+1;
        if(a[i][i]>a[j][j]){
            double z=a[i][i]; a[i][i]=a[j][j]; a[j][j]=z;
            if(vectors) for(int k=0;k<3;k++){z=U[k][i]; U[k][i]=U[k][j]; U[k][j]=z;}
        }
    }
    return {a[0][0],a[1][1],a[2][2]};
}
struct Curve {double f,d,h,b;};
D Curve lookup(const double *p,int n,double k){
    while(n>1 && k>=p[3]){p+=3; n--;}
    if(n==1) return {p[1],p[2],0,0};
    double h=(p[4]-p[1])/(p[3]-p[0]), b=(p[5]-p[2])/(p[3]-p[0]);
    return {p[1]+h*(k-p[0]),p[2]+b*(k-p[0]),h,b};
}
struct Mat {double g,K,psi,a,alpha,gamma,wt,wc,floor;};
struct State {double t,L,z,r,pt,pc,kt,kc,f,b,ct,cc; V dr;};
struct Diff {double f,z,x,y;};
struct Point {
    Mat p; const double *T,*C; int nt,nc;
    V d; double m,q,kt0,kc0;
    D State eval(double t,double x=-1,double y=-1){
        State l; l.t=t; l.L=sqrt(q*q+(p.a/t)*(p.a/t)); l.z=(1-t)*l.L/(1.5*p.g);
        V s=d*t+(m-p.K*p.psi*l.z);
        l.r=weight(s,&l.dr);
        l.pt=fmax(0.,(1-t)*d.z/p.g+l.z*p.psi/3);
        l.pc=fmax(0.,-(1-t)*d.x/p.g-l.z*p.psi/3);
        l.kt=kt0+l.r*l.pt; l.kc=kc0+(1-l.r)*l.pc;
        Curve ft=lookup(T,nt,x<0?l.kt:x),fc=lookup(C,nc,y<0?l.kc:y);
        double w=fmax(s.z,0.)/ft.f, a=1-p.alpha;
        l.b=s.z>0?a*fc.f/ft.f-1-p.alpha:p.gamma;
        l.f=t*q+p.alpha*s.sum()+l.b*s.z-a*fc.f;
        l.ct=-a*w*fc.f*ft.h/ft.f; l.cc=a*(w-1)*fc.h;
        return l;
    }
    D Diff diff(State l,int j=-1){
        double t=l.t, dt=(j<0), dm=(1-dt)*p.K;
        V dd=(V(j==0,j==1,j==2)-(1-dt)/3)*p.g;
        double dq=q?1.5*d.dot(dd)/q:0, a=p.a/t;
        double dz=((1-t)*(q*dq-a*a*dt/t)/(l.L?l.L:1)-l.L*dt)/(1.5*p.g);
        V ds=d*dt+dd*t+(dm-p.K*p.psi*dz), dp=(dd*(1-t)-d*dt)*(1/p.g)+(p.psi*dz/3);
        double dr=l.dr.dot(ds);
        return {dt*q+t*dq+p.alpha*ds.sum()+l.b*ds.z,dz,
                l.pt*dr+l.r*dp.z,-l.pc*dr-(1-l.r)*dp.x*(l.pc>0)};
    }
    D double solve(){
        double t=1,x=kt0,y=kc0;
        for(int it=0;it<24;it++){
            State l=eval(t,x,y);
            double f=l.f,r=x-l.kt,s=y-l.kc;
            if((it==0 && f<=1e-11) || (fabs(f)<1e-12 && fabs(r)<1e-12 && fabs(s)<1e-12)) return t;
            Diff a=diff(l);
            double u=(l.ct*r+l.cc*s-f)/(a.f+l.ct*a.x+l.cc*a.y);
            V step(u,a.x*u-r,a.y*u-s);
            bool ok=false;
            for(int mode=0;mode<2 && !ok;mode++){
                if(mode) step=V((a.x*r+a.y*s-a.f*f)/fmax(1e-30,a.f*a.f+a.x*a.x+a.y*a.y),
                    -(l.ct*f+r)/(1+l.ct*l.ct),-(l.cc*f+s)/(1+l.cc*l.cc));
                for(double h=1;h>1./4096;h*=.5){
                    double v=fmin(1.,t+h*step.x), b=fmax(kt0,x+h*step.y), c=fmax(kc0,y+h*step.z);
                    if(v<=0) continue;
                    State n=eval(v,b,c);
                    if(n.f*n.f+(b-n.kt)*(b-n.kt)+(c-n.kc)*(c-n.kc)<f*f+r*r+s*s){
                        t=v; x=b; y=c; ok=true; break;
                    }
                }
            }
            if(!ok) break;
        }
        double lo=0,hi=1,last=0,prev=1; t=1;
        for(int i=0;i<90;i++){
            double f=eval(t).f;
            if(fabs(f)<1e-12) return t;
            if(f>0) hi=t; else lo=t;
            double u=t-f*(t-prev)/(f-last);
            prev=t; last=f; t=(lo<u && u<hi && i%3)?u:(lo+hi)/2;
        }
        return -1;
    }
};
extern "C" __global__ void cdp(long long n,const double *data,long long nt,long long nc,
    double E,double S,double h,const double *de,const double *old,const double *hn,
    double *stress,double *hist,double *roots,int *invalid,long long linear,double *out){
    int i=blockDim.x*blockIdx.x+threadIdx.x; if(i>=n) return;
    de+=6*i; old+=6*i; hn+=5*i; stress+=6*i; hist+=5*i; out+=linear?36*i:0;
    Mat p=*(const Mat*)data;
    double U[3][3],tr[6], r=(hn[2] || hn[3])?weight(spectrum<false>(old,U)):.5;
    double sc=fmax(p.floor,(1-(1-p.wt*r)*hn[3])*(1-(1-p.wc*(1-r))*hn[2]));
    double vol=(p.K-p.g/3)*(de[0]+de[1]+de[2]);
    for(int j=0;j<6;j++) tr[j]=old[j]/(S*sc)+E/S*(p.g*de[j]+(j<3?vol:0));
    V e=linear?spectrum<true>(tr,U):spectrum<false>(tr,U);
    double m=e.sum()/3; V d=e-m;
    Point a={p,data+9,data+9+3*nt,(int)nt,(int)nc,d,m,sqrt(1.5*d.dot(d)),hn[0]*(E/S),hn[1]*(E/S)};
    double t=linear?roots[i]:a.solve();
    if(!(t>0)){atomicExch(invalid,1); return;}
    if(t==1 && !a.kt0 && !a.kc0){
        if(linear){
            for(int j=0;j<36;j++) out[j]=E*((j%7==0?p.g:0)+(j<18 && j%6<3?p.K-p.g/3:0));
        } else {
            roots[i]=t;
            for(int j=0;j<5;j++) hist[j]=0;
            for(int j=0;j<6;j++) stress[j]=S*tr[j];
        }
        return;
    }
    State l=a.eval(t);
    double kt=a.kt0+h*(l.kt-a.kt0), kc=a.kc0+h*(l.kc-a.kc0);
    Curve T=lookup(a.T,nt,kt), C=lookup(a.C,nc,kc);
    double v=1-h*(1-t), mean=m-h*p.K*p.psi*l.z;
    V s=d*v+mean, dr;
    r=weight(s,&dr);
    double A=1-(1-p.wt*r)*C.d,B=1-(1-p.wc*(1-r))*T.d,scale=fmax(p.floor,A*B);
    if(!linear){
        roots[i]=t; hist[0]=kt*S/E; hist[1]=kc*S/E; hist[2]=T.d; hist[3]=C.d; hist[4]=1-scale;
        for(int j=0;j<6;j++) stress[j]=S*scale*(v*tr[j]+(j<3?mean-v*m:0));
        return;
    }
    // Implicit derivative in the trial eigenbasis, including the off-axis shear modes.
    double shear=scale*p.g*v, P[6][3]; V col[3];
    Diff b=a.diff(l);
    #pragma unroll
    for(int j=0;j<3;j++){
        Diff c=a.diff(l,j);
        double dt=t<1?-(c.f+l.ct*c.x+l.cc*c.y)/(b.f+l.ct*b.x+l.cc*b.y):0;
        double dz=c.z+b.z*dt, dx=c.x+b.x*dt, dy=c.y+b.y*dt;
        V unit(j==0,j==1,j==2);
        V ds=(unit-1./3)*(p.g*v)+p.K*(1-h*p.psi*dz)+d*(h*dt);
        double da=A*B>p.floor?(p.wt*C.d*B-p.wc*T.d*A)*dr.dot(ds)
                  -h*(B*(1-p.wt*r)*C.b*dy+A*(1-p.wc*(1-r))*T.b*dx):0;
        col[j]=ds*scale+s*da-unit*shear;
        double x=U[0][j],y=U[1][j],z=U[2][j];
        P[0][j]=x*x; P[1][j]=y*y; P[2][j]=z*z;
        P[3][j]=sqrt(2.)*x*y; P[4][j]=sqrt(2.)*x*z; P[5][j]=sqrt(2.)*y*z;
    }
    #pragma unroll
    for(int j=0;j<6;j++){
        V q=col[0]*P[j][0]+col[1]*P[j][1]+col[2]*P[j][2];
        #pragma unroll
        for(int k=0;k<6;k++){
            double y=E*((j==k? shear:0)+q.dot(V(P[k][0],P[k][1],P[k][2])));
            if(!isfinite(y)) atomicExch(invalid,1);
            out[6*k+j]=y;
        }
    }
}
"""

@lru_cache(16)
def _device(device, key):
    import cupy as cp
    _, coeff, T, C = _material(*key)
    return cp.RawKernel(_CUDA, "cdp"), cp.asarray(np.r_[coeff, T.ravel(), C.ravel()])


class ConcreteCDP(ConstitutivePlugin):
    plugin_id = "concrete_cdp"
    nonsymmetric = True
    history_vars = tuple(HistoryVar(name, 0.) for name in
                         ("kappa_t", "kappa_c", "damage_t", "damage_c", "damage_eff"))

    def validate_parameters(self, params):
        p = {name: float(params.get(name, default)) for name, default in _DEFAULTS.items()}
        fc, ft, angle, ecc, fb, kc, wt, wc, floor, mu = p.values()
        E = float(params.get("E_pa", math.inf))
        if not (all(map(math.isfinite, p.values())) and E > 0 and min(fc, ft, ecc) > 0
                and 0 <= angle < 90 and 1 < fb < 2 and .5 < kc <= 1 and 0 <= wt <= 1
                and 0 <= wc <= 1 and 0 < floor <= 1 and mu >= 0):
            raise ValueError("Invalid CDP material parameters")
        for name, x in (("tension","cracking_strain"), ("compression","inelastic_strain")):
            if name in params:
                try:
                    p[name] = {j: tuple(map(float, params[name][j])) for j in (x,"nominal_stress","damage")}
                except (TypeError, KeyError) as exc:
                    raise ValueError(f"Invalid {name} table") from exc
                _curve(tuple(p[name].values()), E)
        return p

    def evaluate(self, ctx):
        xp, E, p = ctx.xp, ctx.E_pa, ctx.params
        if not _DEFAULTS.keys() <= p.keys():
            p = self.validate_parameters(p)
        def table(name, x):
            if name in p:
                return tuple(tuple(p[name][j]) for j in (x, "nominal_stress", "damage"))
        key = (E, ctx.nu, tuple(p[j] for j in _DEFAULTS),
               table("tension","cracking_strain"), table("compression","inelastic_strain"))
        mat = _material(*key)
        h = ctx.dt_s/(ctx.dt_s+p["viscosity"]) if ctx.dt_s > 0 else 1.
        n = len(ctx.d_strain)
        hn = xp.zeros((n,5)) if ctx.history_n is None else ctx.history_n
        de, old, hn = (xp.ascontiguousarray(x, dtype=xp.float64) for x in (ctx.d_strain, ctx.stress_rot, hn))
        if xp.__name__ == "cupy":
            kernel, data = _device(xp.cuda.Device().id, key)
            stress, hist, roots = xp.empty_like(de), xp.empty_like(hn), xp.empty(n)
            invalid = xp.zeros(1, dtype=xp.int32)
            args = (n, data, len(mat[2]), len(mat[3]), float(E), float(mat[0]), float(h),
                    de, old, hn, stress, hist, roots, invalid)
            def launch(linear):
                out = xp.empty((n,6,6)) if linear else stress
                if n:
                    kernel(((n+127)//128,), (128,), (*args, int(linear), out))
                    if invalid.get()[0]:
                        raise UDFCutbackError("CDP integration failed")
                return out
            launch(False)
            tangent = lambda: launch(True)
        else:
            stress, hist, tangent = _cpu(de, old, hn, mat, E, h)
        return ConstitutiveOutput(stress, tangent, hist, tangent_convention="mandel")


PLUGINS = (ConcreteCDP(),)

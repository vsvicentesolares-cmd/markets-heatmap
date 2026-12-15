"""US cycle-measurement prototype (research, Dec 2026).

Truth (ex post): CBO output gap = real GDP / potential - 1 (FRED GDPC1, GDPPOT), interpolated to months.
  Phase each month: gap >= 0 or < 0, and rising or falling (centred 6-month change, ex post).
Layer 1, where we are (real time, expanding window, no look-ahead in weights or detrending):
  activity momentum F = first principal component of standardised 3-month annualised changes of the NBER coincident
  series (payrolls, industrial production, real income ex transfers, real manufacturing and trade sales) and minus the
  unemployment change; activity level G = same weights on one-sided HP cycles of their log levels (unemployment inverted).
  Phase = quadrant of (G, F 3-month average).
Layer 2, where we are heading: logistic regression (L2), re-fitted each month on labels already known, for
  P(gap lower in 12 months), from leading indicators.
Benchmarks: today's compass engine (2019+), OECD CLI quadrant, yield-curve-only logit, Chicago Fed CFNAI-MA3."""
import json, os, subprocess, sys
import numpy as np, pandas as pd
from scipy import sparse
from scipy.sparse.linalg import spsolve
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score, brier_score_loss

HERE = os.path.dirname(os.path.abspath(__file__))
D = pd.read_csv(os.path.join(HERE, 'us_data.csv'), index_col=0, parse_dates=True)
FIRST = pd.read_csv(os.path.join(HERE, 'us_first.csv'), index_col=0, parse_dates=True)
D = D[D.index >= '1985-01-01']
END = pd.Timestamp('2026-11-01')
D = D[D.index <= END]
D = D.interpolate(limit=2, limit_area='inside')          # Oct 2025 gap in BLS data (shutdown)
spx = pd.read_csv(os.path.join(HERE, '..', 'raw', 'shiller_sp500.csv'), parse_dates=['Date']).set_index('Date')['SP500']
D['SPX'] = spx.reindex(D.index)

# ---------------------------------------------------------------- truth
gq = (D['GDPC1'] / D['GDPPOT'] - 1).dropna() * 100
gq.index = gq.index + pd.DateOffset(months=1)               # quarter value at its middle month
gap = gq.reindex(D.index).interpolate(limit_area='inside')
dgap = gap.shift(-3) - gap.shift(3)                          # centred 6-month change (ex post)
def quad(lvl, mom):
    out = pd.Series(index=lvl.index, dtype=object)
    ok = lvl.notna() & mom.notna()
    out[ok & (lvl >= 0) & (mom >= 0)] = 'II'; out[ok & (lvl >= 0) & (mom < 0)] = 'III'
    out[ok & (lvl < 0) & (mom < 0)] = 'IV'; out[ok & (lvl < 0) & (mom >= 0)] = 'I'
    return out
truth = quad(gap, dgap)

# ---------------------------------------------------------------- layer 1: activity index, real time
CO = ['PAYEMS', 'INDPRO', 'W875RX1', 'CMRMTSPL']
def hp_last(y, lam=129600):
    """Cycle at the last point of a one-sided HP filter fitted on y (no future data)."""
    n = len(y)
    e = np.ones(n); Dm = sparse.diags([e[:-2], -2 * e[:-2], e[:-2]], [0, 1, 2], shape=(n - 2, n))
    tr = spsolve((sparse.eye(n) + lam * Dm.T @ Dm).tocsc(), y)
    return y[-1] - tr[-1]

def activity(src, start='1995-01-01', series=CO, unr='UNRATE'):
    """Returns DataFrame with F (momentum), G (level) computed with data up to each month only."""
    X = pd.DataFrame({s: np.log(src[s]) for s in series})
    X['U'] = src[unr]
    mom = (X[series].diff(3) * 400).copy(); mom['U'] = -(X['U'].diff(3)) * 4   # annualised % / pp
    rows = []
    for t in X.index[X.index >= start]:
        hist = mom.loc[:t].dropna()
        if len(hist) < 96 or t not in hist.index: rows.append((t, np.nan, np.nan)); continue
        mu, sd = hist.mean(), hist.std()
        Z = (hist - mu) / sd
        w, v = np.linalg.eigh(np.cov(Z.T.values)); load = v[:, -1]; load = load * np.sign(load.sum())
        load = load / load.sum()
        f = float(Z.loc[t].values @ load)
        # level: one-sided HP cycles of log levels (unemployment inverted), standardised on history, same weights
        cyc = []
        for c in series + ['U']:
            y = X[c].loc[:t].dropna().values
            cy = hp_last(y if c != 'U' else -y)
            cyc.append(cy)
        rows.append((t, f, np.array(cyc), load))
    out = []
    # standardise level cycles with the history of real-time cycles themselves
    C = {}
    for r in rows:
        if len(r) == 4: C[r[0]] = r[2]
    Cdf = pd.DataFrame(C, index=series + ['U']).T
    for r in rows:
        t = r[0]
        if len(r) != 4: out.append((t, np.nan, np.nan)); continue
        h = Cdf.loc[:t]
        if len(h) < 24: z = r[2] / Cdf.loc[:t].abs().mean().values      # early: scale by mean absolute cycle
        else: z = (r[2] - 0) / h.std().values
        out.append((t, r[1], float(z @ r[3])))
    A = pd.DataFrame(out, columns=['date', 'F', 'G']).set_index('date')
    A['F3'] = A['F'].rolling(3).mean()
    A['phase'] = quad(A['G'], A['F3'])
    return A

print('building activity index (latest data)...', flush=True)
A = activity(D)

# real-time data check: first releases for the three series that have them since 1985
FD = D.copy()
for s in ['PAYEMS', 'INDPRO', 'UNRATE']:
    if s in FIRST: FD[s] = FIRST[s].reindex(D.index).fillna(D[s])
print('building activity index (first-release data, 3 series)...', flush=True)
A_first = activity(FD, series=['PAYEMS', 'INDPRO'])
A_late3 = activity(D, series=['PAYEMS', 'INDPRO'])

# ---------------------------------------------------------------- benchmarks for layer 1
cli = D['USALOLITOAASTSAM']
cli_phase = quad(cli - 100, cli.diff(3))
cfnai_phase = quad(A['G'], D['CFNAIMA3'])                  # our level, Chicago Fed's momentum

# today's compass engine on the US rows (2019+)
rows = json.load(open(os.path.join(HERE, '..', 'snapshot', 'compass_monthly.json')))['rows']
eng = os.path.join(HERE, '..', 'phase_engine.js')
js = f"const fs=require('fs');const e=new Function(fs.readFileSync('{eng}','utf8')+';return phaseEngine;')();" \
     f"const r=JSON.parse(fs.readFileSync(0,'utf8'));console.log(JSON.stringify(e(r).filter(x=>x.country==='US').map(x=>[x.month,x.phase,x.clock])))"
res = subprocess.run(['node', '-e', js], input=json.dumps([r for r in rows if r['country'] == 'US']), capture_output=True, text=True)
cp = json.loads(res.stdout)
compass = pd.Series({pd.Timestamp(m + '-01'): p for m, p, c in cp})
compass_clock = pd.Series({pd.Timestamp(m + '-01'): c for m, p, c in cp})

def score(est, ref, start, end='2026-05-01'):
    i = est.index[(est.index >= start) & (est.index <= end)]
    e, r = est.reindex(i), ref.reindex(i); ok = e.notna() & r.notna()
    e, r = e[ok], r[ok]
    if not len(r): return None
    exact = (e == r).mean()
    lvl = (e.isin(['II', 'III']) == r.isin(['II', 'III'])).mean()
    mom = (e.isin(['I', 'II']) == r.isin(['I', 'II'])).mean()
    return dict(n=len(r), exact=round(100 * exact), level=round(100 * lvl), direction=round(100 * mom))

REP = {}
REP['layer1'] = {
    'prototype 1995-2026': score(A['phase'], truth, '1995-01-01'),
    'prototype 2019-2026': score(A['phase'], truth, '2019-01-01'),
    'compass 2019-2026': score(compass, truth, '2019-01-01'),
    'compass clock alone 2019-2026': score(compass_clock, truth, '2019-01-01'),
    'OECD CLI quadrant 1995-2026': score(cli_phase, truth, '1995-01-01'),
    'OECD CLI quadrant 2019-2026': score(cli_phase, truth, '2019-01-01'),
    'our level + CFNAI-MA3 momentum 1995-2026': score(cfnai_phase, truth, '1995-01-01'),
    'prototype, 2 series, latest data 1995-2026': score(A_late3['phase'], truth, '1995-01-01'),
    'prototype, 2 series, first-release data 1995-2026': score(A_first['phase'], truth, '1995-01-01'),
    'always the most common phase 1995-2026': None,
}
mc = truth[(truth.index >= '1995-01-01') & (truth.index <= '2026-05-01')].dropna()
REP['layer1']['always the most common phase 1995-2026'] = {'n': len(mc), 'exact': round(100 * mc.value_counts(normalize=True).iloc[0]), 'phase': mc.value_counts().index[0]}

# ---------------------------------------------------------------- layer 2: downturn ahead
H = 12
y = (gap.shift(-H) < gap).astype(float).where(gap.shift(-H).notna())
feat = pd.DataFrame({
    'curve': D['T10Y3M'], 'curve_ch6': D['T10Y3M'].diff(6),
    'baa': D['BAA10Y'], 'baa_ch6': D['BAA10Y'].diff(6), 'nfci': D['NFCI'],
    'claims_ch6': np.log(D['ICSA']).diff(6) * 100, 'permits_ch6': np.log(D['PERMIT']).diff(6) * 100,
    'hours_ch6': D['AWHMAN'].diff(6), 'sent_ch6': D['UMCSENT'].diff(6),
    'cli': D['USALOLITOAASTSAM'] - 100, 'cli_ch3': D['USALOLITOAASTSAM'].diff(3),
    'spx_6m': np.log(D['SPX']).diff(6) * 100, 'sahm': D['SAHMREALTIME'],
})
def walk(cols, start='2000-01-01', C=0.3):
    out = {}
    for t in feat.index[(feat.index >= start)]:
        cut = t - pd.DateOffset(months=H)                    # labels known at t
        Xtr = feat.loc[:cut, cols]; ytr = y.loc[:cut]
        ok = Xtr.notna().all(1) & ytr.notna(); Xtr, ytr = Xtr[ok], ytr[ok]
        xt = feat.loc[[t], cols]
        if len(ytr) < 120 or xt.isna().any(axis=None) or ytr.nunique() < 2: continue
        mu, sd = Xtr.mean(), Xtr.std()
        m = LogisticRegression(C=C, max_iter=2000).fit((Xtr - mu) / sd, ytr)
        out[t] = float(m.predict_proba((xt - mu) / sd)[0, 1])
    return pd.Series(out)
ALL = list(feat.columns)
print('walk-forward logistic models...', flush=True)
P_all = walk(ALL)
P_curve = walk(['curve', 'curve_ch6'])
P_cli = walk(['cli', 'cli_ch3'])
def evalp(p, start='2000-01-01', end=None):
    i = p.index[(p.index >= start) & ((p.index <= end) if end else True)]
    yy = y.reindex(i); pp = p.reindex(i); ok = yy.notna() & pp.notna(); yy, pp = yy[ok], pp[ok]
    if yy.nunique() < 2: return None
    return dict(n=int(len(yy)), auc=round(roc_auc_score(yy, pp), 2), brier=round(brier_score_loss(yy, pp), 3), hit=round(100 * ((pp >= 0.5) == (yy == 1)).mean()))
base = y[(y.index >= '2000-01-01')].dropna()
REP['layer2'] = {
    'target': f'gap lower in {H} months; share of months where it was: {round(100 * base.mean())}%',
    'all leading indicators': evalp(P_all), 'yield curve only': evalp(P_curve), 'OECD CLI only': evalp(P_cli),
    'all leading, 2019+': evalp(P_all, '2019-01-01'), 'yield curve only, 2019+': evalp(P_curve, '2019-01-01'), 'CLI only, 2019+': evalp(P_cli, '2019-01-01'),
}
# today's compass as a downturn call: phase III or IV now -> gap lower in 12 months
cc = compass.reindex(y.index); ok = cc.notna() & y.notna() & (y.index >= '2019-01-01')
REP['layer2']['compass (III/IV = downturn ahead), 2019+'] = dict(n=int(ok.sum()), hit=round(100 * ((cc[ok].isin(['III', 'IV'])) == (y[ok] == 1)).mean()))
cl = cli_phase.reindex(y.index); ok2 = cl.notna() & y.notna() & (y.index >= '2000-01-01')
REP['layer2']['OECD CLI quadrant (III/IV = downturn ahead)'] = dict(n=int(ok2.sum()), hit=round(100 * ((cl[ok2].isin(['III', 'IV'])) == (y[ok2] == 1)).mean()))
# full-sample coefficients for reading (standardised)
Xf = feat[ALL]; ok = Xf.notna().all(1) & y.notna(); mu, sd = Xf[ok].mean(), Xf[ok].std()
mfull = LogisticRegression(C=0.3, max_iter=2000).fit((Xf[ok] - mu) / sd, y[ok])
REP['layer2']['coefficients (standardised, full sample)'] = dict(sorted(((k, round(float(v), 2)) for k, v in zip(ALL, mfull.coef_[0])), key=lambda kv: -abs(kv[1])))

# latest readings
last = A.dropna().index[-1]
REP['latest'] = {'month': str(last.date()), 'level G': round(float(A.loc[last, 'G']), 2), 'momentum F3': round(float(A.loc[last, 'F3']), 2),
                 'prototype phase': A.loc[last, 'phase'], 'compass phase': compass.get(last), 'truth phase (latest CBO data, ex post)': truth.get(last),
                 'P(gap lower in 12m), all leading': round(float(P_all.iloc[-1]), 2), 'as of': str(P_all.index[-1].date()),
                 'P, yield curve only': round(float(P_curve.iloc[-1]), 2)}
json.dump(REP, open(os.path.join(HERE, 'us_results.json'), 'w'), indent=1, default=str)
pd.DataFrame({'truth': truth, 'gap': gap, 'G': A['G'], 'F3': A['F3'], 'prototype': A['phase'], 'compass': compass, 'cli_phase': cli_phase,
              'p_all': P_all, 'p_curve': P_curve, 'usrec': D['USREC'], 'y': y}).to_csv(os.path.join(HERE, 'us_panel.csv'))
print(json.dumps(REP, indent=1, default=str))

# ---------------------------------------------------------------- robustness (added): second truth, other targets
lg = np.log(D['GDPC1'].dropna())
n = len(lg); e = np.ones(n); Dm = sparse.diags([e[:-2], -2 * e[:-2], e[:-2]], [0, 1, 2], shape=(n - 2, n))
trq = spsolve((sparse.eye(n) + 1600 * Dm.T @ Dm).tocsc(), lg.values)
g2 = pd.Series((lg.values - trq) * 100, index=lg.index + pd.DateOffset(months=1)).reindex(D.index).interpolate(limit_area='inside')
truth2 = quad(g2, g2.shift(-3) - g2.shift(3))
REP['layer1_vs_statistical_trend'] = {
    'prototype 1995-2026': score(A['phase'], truth2, '1995-01-01'), 'prototype 2019-2026': score(A['phase'], truth2, '2019-01-01'),
    'compass 2019-2026': score(compass, truth2, '2019-01-01'), 'OECD CLI quadrant 1995-2026': score(cli_phase, truth2, '1995-01-01'),
    'OECD CLI quadrant 2019-2026': score(cli_phase, truth2, '2019-01-01'),
    'agreement of the two truths 1995-2026': score(truth, truth2, '1995-01-01'),
}
for HH, name in ((6, 'gap lower in 6 months'),):
    H = HH; y = (gap.shift(-H) < gap).astype(float).where(gap.shift(-H).notna())
    REP['layer2_' + str(HH)] = {'target': name + f'; base {round(100 * y[y.index >= "2000-01-01"].dropna().mean())}%',
                                'all leading': evalp(walk(ALL)), 'curve only': evalp(walk(['curve', 'curve_ch6'])), 'CLI only': evalp(walk(['cli', 'cli_ch3']))}
# recession (NBER) starting within 12 months, from expansion months only
H = 12
rec = D['USREC']
fut = pd.concat([rec.shift(-k) for k in range(1, 13)], axis=1).max(axis=1)
y = fut.where((rec == 0) & rec.shift(-12).notna())
Pr_all = walk(ALL); Pr_curve = walk(['curve', 'curve_ch6']); Pr_cli = walk(['cli', 'cli_ch3'])
REP['recession12'] = {'target': 'NBER recession in the next 12 months (expansion months only); events since 2000: 2001, 2008, 2020',
                      'all leading': evalp(Pr_all), 'curve only': evalp(Pr_curve), 'CLI only': evalp(Pr_cli)}
REP['latest']['P(recession within 12m), curve only'] = round(float(Pr_curve.iloc[-1]), 2)
REP['latest']['P(recession within 12m), all leading'] = round(float(Pr_all.iloc[-1]), 2)
json.dump(REP, open(os.path.join(HERE, 'us_results.json'), 'w'), indent=1, default=str)
pan = pd.read_csv(os.path.join(HERE, 'us_panel.csv'), index_col=0, parse_dates=True)
pan['truth2'] = truth2; pan['p_rec_curve'] = Pr_curve; pan['p_rec_all'] = Pr_all
pan.to_csv(os.path.join(HERE, 'us_panel.csv'))
for k in ('layer1_vs_statistical_trend', 'layer2_6', 'recession12', 'latest'): print(k, json.dumps(REP[k], default=str))

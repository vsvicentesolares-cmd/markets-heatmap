"""Cycle measurement for US, euro area, UK and Mexico (research, Dec 2026). Same method for every economy:

Truth (ex post): GDP gap to a two-sided HP trend (lambda 1600, quarterly), interpolated to months; for the US also the CBO
  gap. Phase: gap above/below zero and rising/falling (centred 6-month change). Recession: two or more consecutive
  quarters of falling real GDP (US also NBER).
Layer 1 (where we are, real time): activity momentum F = first principal component of standardised 3-month annualised
  changes of the monthly coincident series (and minus the unemployment change); level G = same weights on one-sided HP
  cycles. Phase = quadrant of (G, 3-month average of F). Expanding window: nothing from the future.
Layer 2 (where we are heading): walk-forward logistic regressions (L2), re-fitted each month on labels already known:
  P(activity falls vs trend over the next 6 months) and P(recession starts within 12 months).
Run: python3 cycle_model.py [US EZ UK MX] -> results_<cc>.json, panel_<cc>.csv"""
import json, os, sys, subprocess
import numpy as np, pandas as pd
from scipy import sparse
from scipy.sparse.linalg import spsolve
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score, brier_score_loss

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, '..')
END = pd.Timestamp('2026-11-01')


def rd(name):
    d = pd.read_csv(os.path.join(HERE, name), index_col=0, parse_dates=True)
    d = d[(d.index >= '1985-01-01') & (d.index <= END)]
    return d.reindex(pd.date_range('1985-01-01', END, freq='MS'))


def quad(lvl, mom):
    out = pd.Series(index=lvl.index, dtype=object); ok = lvl.notna() & mom.notna()
    out[ok & (lvl >= 0) & (mom >= 0)] = 'II'; out[ok & (lvl >= 0) & (mom < 0)] = 'III'
    out[ok & (lvl < 0) & (mom < 0)] = 'IV'; out[ok & (lvl < 0) & (mom >= 0)] = 'I'
    return out


def hp(y, lam):
    n = len(y); e = np.ones(n)
    Dm = sparse.diags([e[:-2], -2 * e[:-2], e[:-2]], [0, 1, 2], shape=(n - 2, n))
    return spsolve((sparse.eye(n) + lam * Dm.T @ Dm).tocsc(), y)


def to_month(q, idx):
    """Quarterly series (index = first month of quarter) -> monthly, value at the middle month, interpolated."""
    q = q.dropna(); s = pd.Series(q.values, index=q.index + pd.DateOffset(months=1))
    return s.reindex(idx.union(s.index)).interpolate(limit_area='inside').reindex(idx)


def truth_from_gdp(gdp_q, idx):
    q = gdp_q.dropna(); assert set(q.index.month) <= {1, 4, 7, 10}, 'GDP must be quarterly'; lg = np.log(q.values)
    gap = pd.Series((lg - hp(lg, 1600)) * 100, index=q.index)
    g = to_month(gap, idx)
    return g, quad(g, g.shift(-3) - g.shift(3))


def technical_recession(gdp_q, idx):
    q = gdp_q.dropna(); neg = (q.pct_change() < 0)
    rec_q = (neg & (neg.shift(1) | neg.shift(-1))).astype(int)      # quarters in a run of 2+ falling quarters
    m = pd.Series(0, index=idx, dtype=float)
    for t, v in rec_q.items():
        if v: m[(m.index >= t) & (m.index < t + pd.DateOffset(months=3))] = 1
    m[m.index > q.index[-1] + pd.DateOffset(months=2)] = np.nan
    m[m.index < q.index[0]] = np.nan
    return m


def activity(src, series, unr, start):
    X = pd.DataFrame({s: np.log(src[s]) for s in series}); X['U'] = src[unr]
    mom = (X[series].diff(3) * 400); mom['U'] = -(X['U'].diff(3)) * 4
    res, cyc_hist = [], {}
    for t in X.index[X.index >= start]:
        hist = mom.loc[:t].dropna()
        if len(hist) < 96 or t not in hist.index: continue
        Z = (hist - hist.mean()) / hist.std()
        w, v = np.linalg.eigh(np.cov(Z.T.values)); load = v[:, -1]; load = load * np.sign(load.sum()); load = load / load.sum()
        f = float(Z.loc[t].values @ load)
        cyc = []
        for c in series + ['U']:
            y = X[c].loc[:t].dropna().values; y = y if c != 'U' else -y
            cyc.append(y[-1] - hp(y, 129600)[-1])
        cyc_hist[t] = cyc
        H = pd.DataFrame(cyc_hist).T
        sd = H.std().values if len(H) >= 24 else H.abs().mean().values
        res.append((t, f, float((np.array(cyc) / sd) @ load)))
    A = pd.DataFrame(res, columns=['date', 'F', 'G']).set_index('date').reindex(src.index)
    A['F3'] = A['F'].rolling(3).mean(); A['phase'] = quad(A['G'], A['F3'])
    return A


def score(est, ref, start, end='2026-05-01'):
    i = est.index[(est.index >= start) & (est.index <= end)]
    e, r = est.reindex(i), ref.reindex(i); ok = e.notna() & r.notna(); e, r = e[ok], r[ok]
    if not len(r): return None
    return dict(n=int(len(r)), exact=round(100 * (e == r).mean()), level=round(100 * (e.isin(['II', 'III']) == r.isin(['II', 'III'])).mean()),
                direction=round(100 * (e.isin(['I', 'II']) == r.isin(['I', 'II'])).mean()))


def walk(feat, y, cols, H, start, C=0.3, min_train=120):
    out = {}
    for t in feat.index[feat.index >= start]:
        cut = t - pd.DateOffset(months=H)
        Xtr, ytr = feat.loc[:cut, cols], y.loc[:cut]
        ok = Xtr.notna().all(1) & ytr.notna(); Xtr, ytr = Xtr[ok], ytr[ok]
        xt = feat.loc[[t], cols]
        if len(ytr) < min_train or xt.isna().any(axis=None) or ytr.nunique() < 2 or ytr.sum() < 3: continue
        mu, sd = Xtr.mean(), Xtr.std().replace(0, 1)
        m = LogisticRegression(C=C, max_iter=3000).fit((Xtr - mu) / sd, ytr)
        out[t] = float(m.predict_proba((xt - mu) / sd)[0, 1])
    return pd.Series(out, dtype=float)


def evalp(p, y, start, end=None):
    i = p.index[(p.index >= start) & ((p.index <= end) if end is not None else True)]
    yy, pp = y.reindex(i), p.reindex(i); ok = yy.notna() & pp.notna(); yy, pp = yy[ok], pp[ok]
    if len(yy) < 24 or yy.nunique() < 2: return None
    return dict(n=int(len(yy)), events=round(100 * yy.mean()), auc=round(roc_auc_score(yy, pp), 2), brier=round(brier_score_loss(yy, pp), 3),
                hit=round(100 * ((pp >= 0.5) == (yy == 1)).mean()))


def sahm(u):
    a = u.rolling(3).mean(); return a - a.rolling(12).min()


def compass_history(cc):
    rows = json.load(open(os.path.join(ROOT, 'snapshot', 'compass_monthly.json')))['rows']
    eng = os.path.join(ROOT, 'phase_engine.js')
    js = (f"const fs=require('fs');const e=new Function(fs.readFileSync('{eng}','utf8')+';return phaseEngine;')();"
          f"const r=JSON.parse(fs.readFileSync(0,'utf8'));console.log(JSON.stringify(e(r).map(x=>[x.month,x.phase])))")
    res = subprocess.run(['node', '-e', js], input=json.dumps([r for r in rows if r['country'] == cc]), capture_output=True, text=True)
    return pd.Series({pd.Timestamp(m + '-01'): p for m, p in json.loads(res.stdout)}, dtype=object)


# ---------------------------------------------------------------- per-economy inputs
def inputs(cc):
    if cc == 'US':
        R0 = rd('us_data.csv'); D = R0.interpolate(limit=2, limit_area='inside')
        spx = pd.read_csv(os.path.join(ROOT, 'raw', 'shiller_sp500.csv'), parse_dates=['Date']).set_index('Date')['SP500']
        D['shares'] = spx.reindex(D.index)
        gdp = R0['GDPC1'].dropna()
        feat = pd.DataFrame({'curve': D['T10Y3M'], 'curve_ch6': D['T10Y3M'].diff(6), 'cli': D['USALOLITOAASTSAM'] - 100,
                             'cli_ch3': D['USALOLITOAASTSAM'].diff(3), 'shares_6m': np.log(D['shares']).diff(6) * 100,
                             'unemp_rise': sahm(D['UNRATE']), 'conf_ch6': D['UMCSENT'].diff(6), 'credit': D['BAA10Y'], 'credit_ch6': D['BAA10Y'].diff(6),
                             'claims_ch6': np.log(D['ICSA']).diff(6) * 100})
        cbo = (R0['GDPC1'] / R0['GDPPOT'] - 1).dropna() * 100
        return dict(D=D, gdp=gdp, coin=['PAYEMS', 'INDPRO', 'W875RX1', 'CMRMTSPL'], unr='UNRATE', feat=feat,
                    nber=D['USREC'], cbo=to_month(cbo, D.index), start_l1='1995-01-01', start_l2='2000-01-01')
    if cc == 'EZ':
        D = rd('ez_data.csv'); gdp = D['gdp_es'].dropna()
        # unemployment: FRED/OECD harmonised to Jan 2023, spliced with the compass's Eurostat EA21 series by level difference
        import importlib.util
        sp = importlib.util.spec_from_file_location('ez_inputs', os.path.join(ROOT, 'raw', 'ez_inputs.py')); ez = importlib.util.module_from_spec(sp); sp.loader.exec_module(ez)
        u2 = pd.Series({pd.Timestamp(k + '-01'): v for k, v in ez.URATE.items()}).reindex(D.index)
        u1 = D['unemp_fred']; ov = (u1.notna() & u2.notna()); shift = (u1[ov] - u2[ov]).mean() if ov.any() else 0
        D['unemp_x'] = u1.combine_first(u2 + shift)
        D['curve'] = D['rate10y'] - D['rate3m']
        D = D.interpolate(limit=2, limit_area='inside')
        feat = pd.DataFrame({'curve': D['curve'], 'curve_ch6': D['curve'].diff(6), 'cli': D['cli'] - 100, 'cli_ch3': D['cli'].diff(3),
                             'bconf': D['bconf'] - 100, 'cconf_ch6': D['cconf'].diff(6), 'shares_6m': np.log(D['shares']).diff(6) * 100,
                             'unemp_rise': sahm(D['unemp_x'])})
        return dict(D=D, gdp=gdp, coin=['ip', 'retail'], unr='unemp_x', feat=feat, start_l1='2003-01-01', start_l2='2006-01-01')
    if cc == 'UK':
        D = rd('uk_data.csv'); gdp = D['gdp_ons'].dropna()
        sp = __import__('importlib.util').util.spec_from_file_location('uk_inputs', os.path.join(ROOT, 'raw', 'uk_inputs.py'))
        uk = __import__('importlib.util').util.module_from_spec(sp); sp.loader.exec_module(uk)
        br = pd.Series({pd.Timestamp(k + '-01'): v for k, v in uk.BR.items()}).reindex(D.index)
        D['rate3m_x'] = D['rate3m'].combine_first(br)                   # 3M interbank ended Feb 2026: Bank Rate after
        D['curve'] = D['rate10y'] - D['rate3m_x']
        D = D.interpolate(limit=2, limit_area='inside')
        feat = pd.DataFrame({'curve': D['curve'], 'curve_ch6': D['curve'].diff(6), 'cli': D['cli'] - 100, 'cli_ch3': D['cli'].diff(3),
                             'bconf': D['bconf'] - 100, 'cconf_ch6': D['cconf'].diff(6), 'shares_6m': np.log(D['shares']).diff(6) * 100,
                             'unemp_rise': sahm(D['unemp_ons'])})
        return dict(D=D, gdp=gdp, coin=['ip', 'retail'], unr='unemp_ons', feat=feat, start_l1='1995-01-01', start_l2='2000-01-01')
    if cc == 'MX':
        D = rd('mx_data.csv'); gdp = D['gdp_fred'].dropna()
        us = rd('us_data.csv')
        D['curve'] = D['rate10y'] - D['rate3m']
        D = D.interpolate(limit=2, limit_area='inside')
        feat = pd.DataFrame({'cli': D['cli'] - 100, 'cli_ch3': D['cli'].diff(3), 'shares_6m': np.log(D['shares']).diff(6) * 100,
                             'unemp_rise': sahm(D['unemp']), 'us_curve': us['T10Y3M'], 'us_cli': us['USALOLITOAASTSAM'] - 100,
                             'rate3m_ch6': D['rate3m'].diff(6)})
        return dict(D=D, gdp=gdp, coin=['ip', 'retail'], unr='unemp', feat=feat, start_l1='2000-01-01', start_l2='2005-01-01')
    raise ValueError(cc)


def run(cc):
    I = inputs(cc); D, feat = I['D'], I['feat']; idx = D.index
    gap, truth = truth_from_gdp(I['gdp'], idx)
    rec = I['nber'] if cc == 'US' else technical_recession(I['gdp'], idx)
    A = activity(D, I['coin'], I['unr'], I['start_l1'])
    cli = D['USALOLITOAASTSAM'] if cc == 'US' else D['cli']
    cli_phase = quad(cli - 100, cli.diff(3))
    comp = compass_history(cc)
    R = {'economy': cc, 'truth': 'GDP gap to a two-sided HP trend' + (' (also CBO gap)' if cc == 'US' else ''),
         'recessions': 'NBER' if cc == 'US' else 'two or more quarters of falling real GDP'}
    R['layer1'] = {'prototype': score(A['phase'], truth, I['start_l1']), 'prototype 2019+': score(A['phase'], truth, '2019-01-01'),
                   'compass 2019+': score(comp, truth, '2019-01-01'), 'OECD CLI quadrant': score(cli_phase, truth, I['start_l1']),
                   'OECD CLI quadrant 2019+': score(cli_phase, truth, '2019-01-01')}
    mc = truth[(truth.index >= I['start_l1']) & (truth.index <= '2026-05-01')].dropna()
    R['layer1']['always the most common phase'] = {'exact': round(100 * mc.value_counts(normalize=True).iloc[0]), 'phase': mc.value_counts().index[0]}
    if cc == 'US':
        cbo_truth = quad(I['cbo'], I['cbo'].shift(-3) - I['cbo'].shift(3))
        R['layer1']['prototype vs CBO truth'] = score(A['phase'], cbo_truth, I['start_l1'])
        R['layer1']['compass 2019+ vs CBO truth'] = score(comp, cbo_truth, '2019-01-01')
    # layer 2
    y6 = (gap.shift(-6) < gap).astype(float).where(gap.shift(-6).notna() & gap.notna())
    fut = pd.concat([rec.shift(-k) for k in range(1, 13)], axis=1)
    y12 = fut.max(axis=1).where((rec == 0) & fut.notna().all(axis=1))
    cols = list(feat.columns); curve = [c for c in cols if c.startswith('curve')] or [c for c in cols if c.startswith('us_curve')]
    P = {'slow6_all': walk(feat, y6, cols, 6, I['start_l2']), 'slow6_cli': walk(feat, y6, ['cli', 'cli_ch3'], 6, I['start_l2']),
         'rec12_all': walk(feat, y12, cols, 12, I['start_l2']), 'rec12_curve': walk(feat, y12, curve, 12, I['start_l2']) if curve else pd.Series(dtype=float),
         'rec12_cli': walk(feat, y12, ['cli', 'cli_ch3'], 12, I['start_l2'])}
    R['layer2'] = {'slow6 base rate': round(100 * y6[y6.index >= I['start_l2']].dropna().mean()),
                   'slow6 all leading': evalp(P['slow6_all'], y6, I['start_l2']), 'slow6 CLI only': evalp(P['slow6_cli'], y6, I['start_l2']),
                   'rec12 all leading': evalp(P['rec12_all'], y12, I['start_l2']), 'rec12 curve only': evalp(P['rec12_curve'], y12, I['start_l2']) if curve else None,
                   'rec12 CLI only': evalp(P['rec12_cli'], y12, I['start_l2']),
                   'recession months in sample': [str(t.date())[:7] for t, v in rec[(rec.index >= I['start_l2'])].items() if v == 1 and rec.get(t - pd.DateOffset(months=1), 0) != 1]}
    # full-sample coefficients for reading
    for nm, yy in (('slow6', y6), ('rec12', y12)):
        ok = feat.notna().all(1) & yy.notna(); Xf = feat[ok]; mu, sd = Xf.mean(), Xf.std()
        m = LogisticRegression(C=0.3, max_iter=3000).fit((Xf - mu) / sd, yy[ok])
        R['layer2'][nm + ' coefficients'] = dict(sorted(((k, round(float(v), 2)) for k, v in zip(cols, m.coef_[0])), key=lambda kv: -abs(kv[1]))[:6])
    last = A['phase'].dropna().index[-1]
    R['latest'] = {'month': str(last.date())[:7], 'prototype phase': A.loc[last, 'phase'], 'compass phase': comp.get(last),
                   **{k: (round(float(v.dropna().iloc[-1]), 2), str(v.dropna().index[-1].date())[:7]) for k, v in P.items() if len(v.dropna())}}
    pan = pd.DataFrame({'truth': truth, 'gap': gap, 'G': A['G'], 'F3': A['F3'], 'prototype': A['phase'], 'compass': comp, 'cli_phase': cli_phase,
                        'rec': rec, 'y6': y6, 'y12': y12, **P})
    pan.to_csv(os.path.join(HERE, f'panel_{cc}.csv'))
    json.dump(R, open(os.path.join(HERE, f'results_{cc}.json'), 'w'), indent=1, default=str)
    return R


if __name__ == '__main__':
    for cc in (sys.argv[1:] or ['US', 'EZ', 'UK']):
        print('=====', cc, flush=True)
        print(json.dumps(run(cc), indent=1, default=str))

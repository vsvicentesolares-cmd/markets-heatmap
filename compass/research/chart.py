import importlib.util, sys, io, contextlib
spec = importlib.util.spec_from_file_location('m', 'us_prototype.py'); m = importlib.util.module_from_spec(spec)
with contextlib.redirect_stdout(io.StringIO()): spec.loader.exec_module(m)
import pandas as pd, numpy as np, matplotlib; matplotlib.use('Agg'); import matplotlib.pyplot as plt
from matplotlib.patches import Patch
m.H = 6; m.y = (m.gap.shift(-6) < m.gap).astype(float).where(m.gap.shift(-6).notna())
P6 = m.walk(m.ALL); print('P(gap lower in 6m) latest', P6.index[-1].date(), round(P6.iloc[-1], 2))
COL = {'I': '#2f6fd6', 'II': '#1f9d55', 'III': '#d98c00', 'IV': '#d64545'}
fig, ax = plt.subplots(3, 1, figsize=(12, 7.2), sharex=True, gridspec_kw={'height_ratios': [2.2, 1.3, 1.3]})
rows = [('Truth: CBO output gap', m.truth), ('Truth: statistical trend', m.truth2), ('Prototype (real time)', m.A['phase']), ('OECD leading indicator', m.cli_phase), ('Current compass', m.compass)]
for k, (lab, s) in enumerate(rows):
    s = s.dropna(); s = s[s.index >= '1995-01-01']
    for t, p in s.items():
        ax[0].add_patch(plt.Rectangle((t, len(rows) - 1 - k), pd.Timedelta(days=31), 0.8, color=COL[p], lw=0))
ax[0].set_ylim(-0.1, len(rows)); ax[0].set_yticks([len(rows) - 1 - k + 0.4 for k in range(len(rows))]); ax[0].set_yticklabels([r[0] for r in rows])
ax[0].legend(handles=[Patch(color=COL[p], label=p + ' ' + n) for p, n in zip(['I', 'II', 'III', 'IV'], ['Recovery', 'Expansion', 'Late cycle', 'Contraction'])], ncol=4, loc='upper center', bbox_to_anchor=(0.5, 1.18), frameon=False)
ax[0].set_title('US cycle phase, 1995-2026: two reference definitions vs three estimates', pad=26, loc='left', fontsize=11)
rec = m.D['USREC']
for a in ax[1:]:
    on = False
    for t, v in rec[rec.index >= '1995-01-01'].items():
        if v == 1 and not on: s0 = t; on = True
        if v == 0 and on: a.axvspan(s0, t, color='#ccc', lw=0); on = False
    a.set_ylim(0, 1); a.axhline(0.5, color='#999', lw=0.6, ls='--'); a.spines[['top', 'right']].set_visible(False)
ax[1].plot(P6.index, P6.values, color='#333', lw=1.2); ax[1].set_ylabel('P(activity falls\nvs trend, 6m)', fontsize=9)
ax[2].plot(m.Pr_curve.index, m.Pr_curve.values, color='#d64545', lw=1.2, label='yield curve model')
ax[2].plot(m.Pr_all.index, m.Pr_all.values, color='#333', lw=0.9, alpha=.7, label='all leading indicators')
ax[2].set_ylabel('P(recession\nwithin 12m)', fontsize=9); ax[2].legend(frameon=False, fontsize=8, loc='upper left')
ax[2].set_xlim(pd.Timestamp('1995-01-01'), pd.Timestamp('2026-12-01'))
fig.text(0.01, 0.005, 'Grey bands: NBER recessions. Probabilities are out of sample: each month uses a model fitted only on earlier data. Compass history starts 2019.', fontsize=8, color='#555')
plt.tight_layout(); plt.savefig('us_cycle_prototype.png', dpi=130)

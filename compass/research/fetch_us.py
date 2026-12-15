"""Research (temporary, branch only): long US monthly history for the cycle-measurement prototype.
Writes compass/research/us_data.csv (latest vintage, monthly, 1985+) and us_first.csv (first-release values from
ALFRED, output_type=4, for the coincident series), plus a log."""
import io, os, time, json
import requests, pandas as pd

KEY = os.environ.get('FRED_API_KEY')
H = {'User-Agent': 'compass-research/1.0 (github.com/vsvicentesolares-cmd/markets-heatmap)'}
LOG = []

# id: (aggregation to monthly, note)
SERIES = {
    # coincident (NBER's four plus unemployment, retail sales)
    'INDPRO': 'm', 'PAYEMS': 'm', 'W875RX1': 'm', 'CMRMTSPL': 'm', 'UNRATE': 'm', 'RRSFS': 'm',
    # leading candidates
    'T10Y3M': 'avg', 'T10Y2Y': 'avg', 'BAA10Y': 'avg', 'NFCI': 'avg', 'ICSA': 'avg', 'PERMIT': 'm', 'AWHMAN': 'm',
    'UMCSENT': 'm', 'USALOLITOAASTSAM': 'm', 'TB3MS': 'm', 'GS10': 'm', 'FEDFUNDS': 'm', 'CPIAUCSL': 'm',
    # reference and benchmarks
    'USREC': 'm', 'GDPC1': 'q', 'GDPPOT': 'q', 'RECPROUSM156N': 'm', 'SAHMREALTIME': 'm', 'CFNAI': 'm', 'CFNAIMA3': 'm',
}
FIRST = ['INDPRO', 'PAYEMS', 'W875RX1', 'CMRMTSPL', 'UNRATE', 'RRSFS', 'GDPC1']


def obs(sid, extra=None):
    p = {'series_id': sid, 'api_key': KEY, 'file_type': 'json', 'observation_start': '1985-01-01'}
    p.update(extra or {})
    for i in range(3):
        try:
            r = requests.get('https://api.stlouisfed.org/fred/series/observations', params=p, headers=H, timeout=90)
            r.raise_for_status(); break
        except Exception as e:
            if i == 2: raise
            time.sleep(5 * (i + 1))
    o = r.json()['observations']
    s = pd.Series({pd.Timestamp(x['date']): float(x['value']) for x in o if x['value'] not in ('.', '')}, dtype=float)
    return s.sort_index()


cols = {}
for sid, how in SERIES.items():
    try:
        s = obs(sid)
        if how == 'avg': s = s.resample('MS').mean()
        elif how == 'q': s = s.resample('QS').last()
        else: s = s.resample('MS').last()
        cols[sid] = s; LOG.append(f'{sid}: {s.index.min().date()}..{s.index.max().date()} n={s.notna().sum()}')
    except Exception as e:
        LOG.append(f'{sid}: FAIL {e!r}'[:200])
df = pd.DataFrame(cols)
df.index.name = 'date'
here = os.path.dirname(os.path.abspath(__file__))
df.to_csv(os.path.join(here, 'us_data.csv'), float_format='%.6g')

first = {}
for sid in FIRST:
    try:
        s = obs(sid, {'output_type': 4, 'realtime_start': '1776-07-04', 'realtime_end': '9999-12-31'})
        first[sid] = s.resample('QS' if sid == 'GDPC1' else 'MS').last()
        LOG.append(f'{sid} first release: {s.index.min().date()}..{s.index.max().date()} n={len(s)}')
    except Exception as e:
        LOG.append(f'{sid} first release: FAIL {e!r}'[:200])
pd.DataFrame(first).rename_axis('date').to_csv(os.path.join(here, 'us_first.csv'), float_format='%.6g')
open(os.path.join(here, 'fetch_log.txt'), 'w').write('\n'.join(LOG) + '\n')
print('\n'.join(LOG))

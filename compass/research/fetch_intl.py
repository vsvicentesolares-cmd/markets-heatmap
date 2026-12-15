"""Research (branch only): long monthly/quarterly history for the euro area, UK and Mexico.
Writes compass/research/{ez,uk,mx}_data.csv (columns = series, index = month) and intl_log.txt with what was found.
Sources: OECD Data Explorer (CLI, confidence, financial markets, industrial production, unemployment, quarterly GDP),
Eurostat, ONS, FRED, Yahoo."""
import io, os, time, json
import requests, pandas as pd

H = {'User-Agent': 'compass-research/1.0 (github.com/vsvicentesolares-cmd/markets-heatmap)'}
LOG = []
KEY = os.environ.get('FRED_API_KEY')
HERE = os.path.dirname(os.path.abspath(__file__))


def get(url, params=None, tries=3, timeout=120, headers=H):
    for i in range(tries):
        try:
            r = requests.get(url, params=params, headers=headers, timeout=timeout); r.raise_for_status(); return r
        except Exception:
            if i == tries - 1: raise
            time.sleep(5 * (i + 1))


def mkey(p):
    p = str(p)
    if '-Q' in p: y, q = p.split('-Q'); return pd.Timestamp(f'{y}-{(int(q) - 1) * 3 + 1:02d}-01')
    return pd.Timestamp(p[:7] + '-01')


def fred(sid, how='m'):
    r = get('https://api.stlouisfed.org/fred/series/observations', {'series_id': sid, 'api_key': KEY, 'file_type': 'json', 'observation_start': '1985-01-01'})
    s = pd.Series({pd.Timestamp(o['date']): float(o['value']) for o in r.json()['observations'] if o['value'] not in ('.', '')}).sort_index()
    return s.resample('MS').mean() if how == 'avg' else s.resample('QS' if how == 'q' else 'MS').last()


def oecd(flow, key, start='1985-01'):
    r = get(f'https://sdmx.oecd.org/public/rest/data/{flow}/{key}', {'startPeriod': start, 'format': 'csvfilewithlabels'}, timeout=240)
    return pd.read_csv(io.StringIO(r.text), low_memory=False)


def eurostat(ds, params):
    j = get(f'https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/{ds}', params + [('format', 'JSON'), ('lang', 'EN')]).json()
    ids, sizes = j['id'], j['size']
    if any(s != 1 for i, s in zip(ids, sizes) if i != 'time'): raise ValueError(f'{ds}: several series {dict(zip(ids, sizes))}')
    tpos = {v: k for k, v in j['dimension']['time']['category']['index'].items()}
    return pd.Series({mkey(tpos[int(i)]): float(v) for i, v in j.get('value', {}).items()}).sort_index()


def ons(path, kind='months'):
    j = get(f'https://www.ons.gov.uk/{path}/data').json()
    mon = {m: i + 1 for i, m in enumerate('JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC'.split())}
    out = {}
    for o in j.get(kind, []):
        if o['value'] in ('', None): continue
        y, m = o['date'].split()
        out[pd.Timestamp(f'{y}-{mon[m]:02d}-01') if kind == 'months' else pd.Timestamp(f'{y}-{(int(m[1]) - 1) * 3 + 1:02d}-01')] = float(o['value'])
    return pd.Series(out).sort_index()


def yahoo(t):
    import yfinance as yf
    df = yf.download(t, start='1985-01-01', interval='1mo', auto_adjust=False, progress=False)
    if isinstance(df.columns, pd.MultiIndex): df.columns = df.columns.get_level_values(0)
    s = df['Close'].dropna(); s.index = s.index.to_period('M').to_timestamp(); return s


DATA = {'ez': {}, 'uk': {}, 'mx': {}}
def put(cc, name, fn):
    try:
        s = fn(); s = s[~s.index.duplicated()].dropna()
        DATA[cc][name] = s; LOG.append(f'{cc}.{name}: {s.index.min().date()}..{s.index.max().date()} n={len(s)}')
    except Exception as e:
        LOG.append(f'{cc}.{name}: FAIL {type(e).__name__}: {str(e)[:180]}')

AREA = {'ez': 'EA20', 'uk': 'GBR', 'mx': 'MEX'}

# ---- OECD: CLI and confidence (euro area CLI = G4E)
try:
    df = oecd('OECD.SDD.STES,DSD_STES@DF_CLI,', 'G4E+EA20+GBR+MEX.M.LI+BCICP+CCICP......')
    df = df[(df['ADJUSTMENT'] == 'AA') & (df['TRANSFORMATION'] == 'IX')]
    for cc, a in AREA.items():
        for meas, nm in (('LI', 'cli'), ('BCICP', 'bconf'), ('CCICP', 'cconf')):
            area = 'G4E' if (cc == 'ez' and meas == 'LI') else a
            g = df[(df['REF_AREA'] == area) & (df['MEASURE'] == meas)]
            put(cc, nm, lambda g=g: pd.Series(g['OBS_VALUE'].values, index=[mkey(p) for p in g['TIME_PERIOD']]).sort_index())
except Exception as e: LOG.append(f'OECD CLI: FAIL {e!r}'[:200])

# ---- OECD financial markets (3M rate, 10Y rate, share prices)
try:
    df = oecd('OECD.SDD.STES,DSD_STES@DF_FINMARK,', 'EA20+GBR+MEX.M.........')
    LOG.append('FINMARK measures: ' + str(df.groupby(['REF_AREA', 'MEASURE']).size().to_dict())[:600])
    for cc, a in AREA.items():
        for meas, nm in (('IR3TIB', 'rate3m'), ('IRLT', 'rate10y'), ('SHARE', 'shares')):
            g = df[(df['REF_AREA'] == a) & (df['MEASURE'] == meas)]
            if 'UNIT_MEASURE' in g and g['UNIT_MEASURE'].nunique() > 1: g = g[g['UNIT_MEASURE'] == g['UNIT_MEASURE'].iloc[0]]
            if 'TRANSFORMATION' in g and g['TRANSFORMATION'].nunique() > 1: g = g[g['TRANSFORMATION'] == '_Z'] if (g['TRANSFORMATION'] == '_Z').any() else g
            put(cc, nm, lambda g=g: pd.Series(g['OBS_VALUE'].values, index=[mkey(p) for p in g['TIME_PERIOD']]).groupby(level=0).last().sort_index())
except Exception as e: LOG.append(f'OECD FINMARK: FAIL {e!r}'[:200])

# ---- OECD industrial production and retail volumes
try:
    df = oecd('OECD.SDD.STES,DSD_STES@DF_INDSERV,', 'EA20+GBR+MEX.M.........')
    LOG.append('INDSERV combos: ' + json.dumps({str(k): v for k, v in df.groupby(['REF_AREA', 'MEASURE', 'ACTIVITY', 'ADJUSTMENT', 'UNIT_MEASURE']).size().to_dict().items()})[:1500])
    for cc, a in AREA.items():
        for meas, act, nm in (('PRVM', 'BTE', 'ip'), ('TOVM', 'G47', 'retail')):
            g = df[(df['REF_AREA'] == a) & (df['MEASURE'] == meas) & (df['ACTIVITY'] == act)]
            if 'ADJUSTMENT' in g and (g['ADJUSTMENT'] == 'Y').any(): g = g[g['ADJUSTMENT'] == 'Y']
            if 'UNIT_MEASURE' in g and g['UNIT_MEASURE'].nunique() > 1: g = g[g['UNIT_MEASURE'] == 'IX'] if (g['UNIT_MEASURE'] == 'IX').any() else g
            put(cc, nm, lambda g=g: pd.Series(g['OBS_VALUE'].values, index=[mkey(p) for p in g['TIME_PERIOD']]).groupby(level=0).last().sort_index())
except Exception as e: LOG.append(f'OECD INDSERV: FAIL {e!r}'[:200])

# ---- OECD monthly unemployment
try:
    df = oecd('OECD.SDD.TPS,DSD_LFS@DF_IALFS_UNE_M,', 'all', '1985-01')
    df = df[df['REF_AREA'].isin(['EA20', 'GBR', 'MEX'])]
    LOG.append('UNE combos: ' + json.dumps({str(k): v for k, v in df.groupby([c for c in ['REF_AREA', 'MEASURE', 'UNIT_MEASURE', 'ADJUSTMENT', 'SEX', 'AGE'] if c in df.columns]).size().to_dict().items()})[:1200])
    for cc, a in AREA.items():
        g = df[df['REF_AREA'] == a]
        for c, v in (('ADJUSTMENT', 'Y'), ('SEX', '_T'), ('AGE', 'Y_GE15'), ('UNIT_MEASURE', 'PT_LF_SUB')):
            if c in g and (g[c] == v).any(): g = g[g[c] == v]
        put(cc, 'unemp', lambda g=g: pd.Series(g['OBS_VALUE'].values, index=[mkey(p) for p in g['TIME_PERIOD']]).groupby(level=0).last().sort_index())
except Exception as e: LOG.append(f'OECD UNE: FAIL {e!r}'[:200])

# ---- quarterly real GDP (OECD QNA volume SA; plus national cross-checks)
try:
    try: df = oecd('OECD.SDD.NAD,DSD_NAMAIN1@DF_QNA,', 'Q.Y.EA20+GBR+MEX.S1..B1GQ._Z...XDC.L..', '1990-Q1')
    except Exception as e:
        LOG.append(f'QNA narrow key failed {e!r}'[:150]); df = oecd('OECD.SDD.NAD,DSD_NAMAIN1@DF_QNA,', 'Q..EA20+GBR+MEX..........', '1990-Q1')
    df = df[(df['TRANSACTION'] == 'B1GQ') & (df['PRICE_BASE'] == 'L') & (df['ADJUSTMENT'] == 'Y') & (df['UNIT_MEASURE'] == 'XDC')]
    if 'TRANSFORMATION' in df: df = df[df['TRANSFORMATION'] == 'N'] if (df['TRANSFORMATION'] == 'N').any() else df
    for cc, a in AREA.items():
        g = df[(df['REF_AREA'] == a)]
        put(cc, 'gdp', lambda g=g: pd.Series(g['OBS_VALUE'].values, index=[mkey(p) for p in g['TIME_PERIOD']]).groupby(level=0).last().sort_index())
except Exception as e: LOG.append(f'OECD QNA GDP: FAIL {e!r}'[:200])
put('ez', 'gdp_es', lambda: eurostat('namq_10_gdp', [('geo', 'EA20'), ('unit', 'CLV10_MEUR'), ('s_adj', 'SCA'), ('na_item', 'B1GQ'), ('sinceTimePeriod', '1990-Q1')]))
put('uk', 'gdp_ons', lambda: ons('economy/grossdomesticproductgdp/timeseries/abmi/qna', 'quarters'))
put('mx', 'gdp_fred', lambda: fred('NGDPRSAXDCMXQ', 'q'))

# ---- euro area national/Eurostat monthly
put('ez', 'ip_es', lambda: eurostat('sts_inpr_m', [('geo', 'EA20'), ('unit', 'I21'), ('s_adj', 'SCA'), ('nace_r2', 'B-D'), ('sinceTimePeriod', '1985-01')]))
put('ez', 'retail_es', lambda: eurostat('sts_trtu_m', [('geo', 'EA20'), ('unit', 'I21'), ('s_adj', 'SCA'), ('nace_r2', 'G47'), ('indic_bt', 'VOL_SLS'), ('sinceTimePeriod', '1985-01')]))
put('ez', 'unemp_es', lambda: eurostat('une_rt_m', [('geo', 'EA'), ('s_adj', 'SA'), ('age', 'TOTAL'), ('sex', 'T'), ('unit', 'PC_ACT'), ('sinceTimePeriod', '1985-01')]))
put('ez', 'unemp_fred', lambda: fred('LRHUTTTTEZM156S'))
put('ez', 'esi', lambda: eurostat('ei_bssi_m_r2', [('geo', 'EA20'), ('s_adj', 'SA'), ('indic', 'BS-ESI-I'), ('sinceTimePeriod', '1985-01')]))
put('ez', 'rate10y_fred', lambda: fred('IRLTLT01EZM156N'))
put('ez', 'rate3m_fred', lambda: fred('IR3TIB01EZM156N'))
put('ez', 'shares_y', lambda: yahoo('^STOXX50E'))
# ---- UK national monthly
put('uk', 'gva_m', lambda: ons('economy/grossdomesticproductgdp/timeseries/ecy2/mgdp'))
put('uk', 'prod_m', lambda: ons('economy/grossdomesticproductgdp/timeseries/ecy4/mgdp'))
put('uk', 'unemp_ons', lambda: ons('employmentandlabourmarket/peoplenotinwork/unemployment/timeseries/mgsx/lms'))
put('uk', 'emprate', lambda: ons('employmentandlabourmarket/peopleinwork/employmentandemployeetypes/timeseries/lf24/lms'))
put('uk', 'retail_ons', lambda: ons('businessindustryandtrade/retailindustry/timeseries/j5ek/drsi'))
put('uk', 'rate10y_fred', lambda: fred('IRLTLT01GBM156N'))
put('uk', 'rate3m_fred', lambda: fred('IR3TIB01GBM156N'))
put('uk', 'shares_y', lambda: yahoo('^FTSE'))
# ---- Mexico
put('mx', 'rate10y_fred', lambda: fred('IRLTLT01MXM156N'))
put('mx', 'rate3m_fred', lambda: fred('IR3TIB01MXM156N'))
put('mx', 'shares_y', lambda: yahoo('^MXX'))
put('mx', 'usd_mxn', lambda: yahoo('MXN=X'))

for cc, d in DATA.items():
    if d: pd.DataFrame(d).rename_axis('date').sort_index().to_csv(os.path.join(HERE, f'{cc}_data.csv'), float_format='%.6g')
open(os.path.join(HERE, 'intl_log.txt'), 'w').write('\n'.join(LOG) + '\n')
print('\n'.join(LOG))

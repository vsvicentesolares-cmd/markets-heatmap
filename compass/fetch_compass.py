"""Economic Cycle Compass feed. Runs in GitHub Actions (open internet), writes compass/feed.json.

Each series is {key, mode, data: {period: value}, source, last}; compass_tools.py applies them over the frozen
inputs in raw/. A source that fails is logged in "log" and skipped: the previous values stay in place.
Modes: replace (official series, revisions welcome), fill (market series: only new periods, history kept),
chain (extend a level series past its last period with this source's growth rates),
splice (extend a rate series past its last period with this source's changes).
"""
import datetime as dt, io, json, math, os, re, sys, time
import requests
import pandas as pd

UA = {'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) compass-feed/1.0 (github.com/vsvicentesolares-cmd/markets-heatmap)'}
START = '2018-01-01'
OUT = {'generated': dt.datetime.utcnow().strftime('%Y-%m-%dT%H:%MZ'), 'series': [], 'log': []}
CUR = dt.date.today().strftime('%Y-%m')          # month in progress: market series stop before it


def log(msg):
    print(msg, file=sys.stderr); OUT['log'].append(msg)


def add(key, data, source, mode='replace', nd=4):
    data = {k: round(float(v), nd) for k, v in data.items() if v is not None and not (isinstance(v, float) and math.isnan(v))}
    if not data:
        log(f'{key}: empty from {source}'); return
    OUT['series'].append({'key': key, 'mode': mode, 'source': source, 'last': max(data), 'data': dict(sorted(data.items()))})


def get(url, params=None, tries=3):
    for i in range(tries):
        try:
            r = requests.get(url, params=params, headers=UA, timeout=90)
            r.raise_for_status(); return r
        except Exception as e:
            if i == tries - 1: raise
            time.sleep(5 * (i + 1))


def safe(name):
    def deco(fn):
        def run():
            try: fn()
            except Exception as e: log(f'{name}: {type(e).__name__}: {str(e)[:200]}')
        return run
    return deco


# ---------------------------------------------------------------- sources
def fred(sid, start=START, avg=False, quarterly=False):
    url = f'https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd={start}' + ('&fq=Monthly&fam=avg' if avg else '')
    df = pd.read_csv(io.StringIO(get(url).text))
    vals = pd.to_numeric(df.iloc[:, 1], errors='coerce')
    return {str(d)[:7]: float(v) for d, v in zip(df.iloc[:, 0], vals) if pd.notna(v)}


def eurostat(ds, params):
    """Eurostat JSON-stat 2.0, one series (every dimension but time fixed by params)."""
    url = f'https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/{ds}'
    j = get(url, params=params + [('format', 'JSON'), ('lang', 'EN')]).json()
    ids, sizes = j['id'], j['size']
    if any(s != 1 for i, s in zip(ids, sizes) if i != 'time'):
        raise ValueError(f'{ds}: more than one series {dict(zip(ids, sizes))}')
    tpos = {v: k for k, v in j['dimension']['time']['category']['index'].items()}
    out = {}
    for idx, v in j.get('value', {}).items():
        p = tpos[int(idx)]
        if '-Q' in p: y, q = p.split('-Q'); p = f'{y}-{(int(q) - 1) * 3 + 1:02d}'
        out[p] = float(v)
    return out


def ecb(key):
    df = pd.read_csv(io.StringIO(get(f'https://data-api.ecb.europa.eu/service/data/{key}', params={'format': 'csvdata', 'startPeriod': '2018-01'}).text))
    return {str(p)[:7]: float(v) for p, v in zip(df['TIME_PERIOD'], df['OBS_VALUE']) if pd.notna(v)}


def ons(path, kind):
    """ONS time series JSON: kind 'months' or 'quarters'."""
    j = get(f'https://www.ons.gov.uk/{path}/data').json()
    mon = {m: i + 1 for i, m in enumerate('JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC'.split())}
    out = {}
    for o in j.get(kind, []):
        d, v = o['date'], o['value']
        if v in ('', None): continue
        if kind == 'months': y, m = d.split(); out[f'{y}-{mon[m]:02d}'] = float(v)
        else: y, q = d.split(); out[f'{y}-{(int(q[1]) - 1) * 3 + 1:02d}'] = float(v)
    return out


_YF = {}
def yf_daily(t):
    if t not in _YF:
        import yfinance as yf
        df = yf.download(t, start='2018-11-01', interval='1d', auto_adjust=False, progress=False)
        if isinstance(df.columns, pd.MultiIndex): df.columns = df.columns.get_level_values(0)
        _YF[t] = df
    return _YF[t]


def yf_month(t, how='last', col='Close'):
    s = yf_daily(t)[col].dropna()
    g = s.groupby(s.index.to_period('M'))
    s = g.last() if how == 'last' else g.mean()
    return {str(p): float(v) for p, v in s.items() if str(p) < CUR}


def worldperatio(slug):
    html = get(f'https://worldperatio.com/area/{slug}/').text
    m = re.search(r'detailPE_data\s*=\s*\[(.*?)\];', html, re.S)
    if not m: raise ValueError('detailPE_data not found')
    pts = re.findall(r'Date\.UTC\((\d+),\s*(\d+),\s*\d+\)\s*,\s*([\d.]+)\]', m.group(1))
    return {f'{y}-{int(mo) + 1:02d}': float(v) for y, mo, v in pts if int(y) >= 2018}


def multpl(path):
    html = get(f'https://www.multpl.com/{path}/table/by-month').text
    df = pd.read_html(io.StringIO(html))[0]
    out = {}
    for d, v in zip(df.iloc[:, 0], df.iloc[:, 1]):
        try: p = pd.to_datetime(d).strftime('%Y-%m')
        except Exception: continue
        if p < '2018-01': continue
        s = str(v); est = ('estimate' in s.lower()) or ('†' in s)
        n = re.sub(r'[^\d.\-]', '', s.replace('estimate', ''))
        if n: out[p] = (float(n), est)
    return out


def ameco(var, codes):
    url = 'https://ec.europa.eu/economy_finance/ameco/wq/series'
    years = ','.join(str(y) for y in range(2018, dt.date.today().year + 3))
    html = get(url, params={'fullVariable': f'1.0.0.0.{var}', 'countries': ','.join(codes), 'years': years, 'Lastyear': '0', 'Yearorder': 'ASC'}).text
    df = pd.read_html(io.StringIO(html))[0]
    out = {}
    for _, r in df.iterrows():
        name = ' '.join(str(x) for x in r.iloc[:3])
        out[name] = {str(c): float(r[c]) for c in df.columns if re.fullmatch(r'\d{4}', str(c)) and pd.notna(pd.to_numeric(r[c], errors='coerce'))}
    return out


# ---------------------------------------------------------------- series
@safe('us_fred')
def us():
    for f, col, sid, q in [('us_rates.csv', 'UNRATE', 'UNRATE', 0), ('us_rates.csv', 'FEDFUNDS', 'FEDFUNDS', 0), ('us_rates.csv', 'GS10', 'GS10', 0),
                           ('us_rates.csv', 'GS2', 'GS2', 0), ('us_prices.csv', 'CPIAUCSL', 'CPIAUCSL', 0), ('us_prices.csv', 'PCEPILFE', 'PCEPILFE', 0),
                           ('us_prices.csv', 'PALLFNFINDEXM', 'PALLFNFINDEXM', 0), ('us_gdp_q.csv', 'GDPC1', 'GDPC1', 1),
                           ('us_gdp_q.csv', 'GDPPOT', 'GDPPOT', 1), ('us_gdp_q.csv', 'NROU', 'NROU', 1)]:
        try: add(f'{f}:{col}', fred(sid, '2019-01-01'), f'FRED {sid}')
        except Exception as e: log(f'FRED {sid}: {e!r}'[:200])


@safe('us_market')
def us_market():
    add('shiller_sp500.csv:SP500', yf_month('^GSPC', 'mean'), 'Yahoo ^GSPC monthly average close', 'fill', 2)
    pe = multpl('s-p-500-pe-ratio'); eps = multpl('s-p-500-earnings'); dy = multpl('s-p-500-dividend-yield')
    add('us_sp500_eps_pe.csv:pe_ttm', {p: v for p, (v, e) in pe.items()}, 'multpl S&P 500 P/E by month', 'replace', 2)
    add('us_sp500_eps_pe.csv:pe_estimate', {p: 1 if e else 0 for p, (v, e) in pe.items()}, 'multpl estimate flag', 'replace', 0)
    add('us_sp500_eps_pe.csv:eps_ttm', {p: v for p, (v, e) in eps.items() if not e}, 'multpl S&P 500 TTM earnings', 'replace', 2)
    add('us_divyield.csv:dy', {p: v for p, (v, e) in dy.items()}, 'multpl S&P 500 dividend yield', 'replace', 2)


@safe('es')
def es():
    add('es_inputs.URATE', fred('LRHUTTTTESM156S', '2019-01-01'), 'FRED LRHUTTTTESM156S')
    add('es_inputs.URATE', eurostat('une_rt_m', [('geo', 'ES'), ('s_adj', 'SA'), ('age', 'TOTAL'), ('sex', 'T'), ('unit', 'PC_ACT'), ('sinceTimePeriod', '2019-01')]), 'Eurostat une_rt_m ES (changes)', 'splice')
    add('es_inputs.Y10', fred('IRLTLT01ESM156N', '2019-01-01'), 'FRED IRLTLT01ESM156N', nd=3)
    add('es_inputs.DEPO', fred('ECBDFR', '2019-01-01', avg=True), 'FRED ECBDFR monthly average', nd=2)
    add('es_inputs.EUR3M', ecb('FM/M.U2.EUR.RT.MM.EURIBOR3MD_.HSTA'), 'ECB 3M Euribor monthly average', nd=3)
    add('es_inputs.CORE', eurostat('prc_hicp_minr', [('geo', 'ES'), ('unit', 'RCH_A'), ('coicop18', 'TOT_X_NRG_FOOD'), ('sinceTimePeriod', '2026-01')]), 'Eurostat prc_hicp_minr ES core', nd=1)
    add('es_inputs.GDPQ', fred('CLVMNACSCAB1GQES', '2018-01-01'), 'FRED CLVMNACSCAB1GQES', nd=1)
    add('es_inputs.GDPQ', eurostat('namq_10_gdp', [('geo', 'ES'), ('unit', 'CLV10_MEUR'), ('s_adj', 'SCA'), ('na_item', 'B1GQ'), ('sinceTimePeriod', '2024-Q1')]), 'Eurostat namq_10_gdp ES (growth)', 'chain', 1)
    add('es_inputs.IBEX', yf_month('^IBEX'), 'Yahoo ^IBEX month-end close', 'fill', 1)


@safe('mx')
def mx():
    add('mx_inputs.URATE', fred('LRHUTTTTMXM156S', '2005-01-01'), 'FRED LRHUTTTTMXM156S', nd=3)
    add('mx_inputs.Y10', fred('IRLTLT01MXM156N', '2019-01-01'), 'FRED IRLTLT01MXM156N', nd=3)
    add('mx_inputs.TIIE3M', fred('IR3TIB01MXM156N', '2019-01-01'), 'FRED IR3TIB01MXM156N', nd=3)
    add('mx_inputs.GDPQ', fred('NGDPRSAXDCMXQ', '2005-01-01'), 'FRED NGDPRSAXDCMXQ', nd=1)
    add('mx_inputs.IPC', yf_month('^MXX'), 'Yahoo ^MXX month-end close', 'fill', 2)


@safe('uk')
def uk():
    add('uk_inputs.URATE', fred('LRHUTTTTGBM156S', '2019-01-01'), 'FRED LRHUTTTTGBM156S', nd=2)
    try: add('uk_inputs.URATE', ons('employmentandlabourmarket/peoplenotinwork/unemployment/timeseries/mgsx/lms', 'months'), 'ONS MGSX (changes)', 'splice', 1)
    except Exception as e: log(f'ONS MGSX: {e!r}'[:200])
    add('uk_inputs.Y10', fred('IRLTLT01GBM156N', '2019-01-01'), 'FRED IRLTLT01GBM156N')
    add('uk_inputs.GDPQ', fred('NGDPRSAXDCGBQ', '2018-01-01'), 'FRED NGDPRSAXDCGBQ', nd=1)
    try: add('uk_inputs.GDPQ', ons('economy/grossdomesticproductgdp/timeseries/abmi/qna', 'quarters'), 'ONS ABMI (growth)', 'chain', 1)
    except Exception as e: log(f'ONS ABMI: {e!r}'[:200])
    try:
        url = ('https://www.bankofengland.co.uk/boeapps/database/_iadb-fromshowcolumns.asp?csv.x=yes&Datefrom=01/Jan/2019'
               '&Dateto=now&SeriesCodes=IUDBEDR&CSVF=TN&UsingCodes=Y&VPD=Y&VFD=N')
        df = pd.read_csv(io.StringIO(get(url).text))
        df['p'] = pd.to_datetime(df.iloc[:, 0], format='%d %b %Y').dt.strftime('%Y-%m')
        add('uk_inputs.BR', {p: float(g.iloc[-1, 1]) for p, g in df.groupby('p') if p < CUR}, 'Bank of England IUDBEDR month end', nd=2)
    except Exception as e: log(f'BoE Bank Rate: {e!r}'[:200])
    add('pe_inputs.FTSE', yf_month('^FTSE'), 'Yahoo ^FTSE month-end close', 'fill', 2)
    tr = yf_month('ISF.L', 'last', 'Adj Close'); ks = sorted(tr)
    add('uk_inputs.EQ_TR', {b: (tr[b] / tr[a] - 1) * 100 for a, b in zip(ks, ks[1:])}, 'Yahoo ISF.L adjusted close, monthly % change', 'fill', 1)


@safe('ez')
def ez():
    add('ez_inputs.URATE', eurostat('une_rt_m', [('geo', 'EA21'), ('s_adj', 'SA'), ('age', 'TOTAL'), ('sex', 'T'), ('unit', 'PC_ACT'), ('sinceTimePeriod', '2018-10')]), 'Eurostat une_rt_m EA21', nd=1)
    for k, c in (('CPI', 'TOTAL'), ('CORE', 'TOT_X_NRG_FOOD')):
        add(f'ez_inputs.{k}', eurostat('prc_hicp_minr', [('geo', 'EA'), ('unit', 'RCH_A'), ('coicop18', c), ('sinceTimePeriod', '2026-01')]), f'Eurostat prc_hicp_minr EA {c}', nd=1)
    for k, mat in (('Y2', 'Y2'), ('Y10', 'Y10')):
        add(f'ez_inputs.{k}', eurostat('irt_euryld_m', [('yld_curv', 'SPOT_RT'), ('bonds', 'CGB_EA'), ('maturity', mat), ('sinceTimePeriod', '2018-10')]), f'Eurostat irt_euryld_m CGB_EA {mat}', nd=5)
    add('ez_inputs.GDPQ', eurostat('namq_10_gdp', [('geo', 'EA20'), ('unit', 'CLV10_MEUR'), ('s_adj', 'SCA'), ('na_item', 'B1GQ'), ('sinceTimePeriod', '2018-Q1')]), 'Eurostat namq_10_gdp EA20', nd=1)
    for k, sid in (('IT10', 'IRLTLT01ITM156N'), ('FR10', 'IRLTLT01FRM156N'), ('DE10', 'IRLTLT01DEM156N')):
        add(f'ez_inputs.{k}', fred(sid, '2019-01-01'), f'FRED {sid}')
    add('ez_inputs.SX5E', yf_month('^STOXX50E'), 'Yahoo ^STOXX50E month-end close', 'fill', 2)


@safe('pe')
def pe():
    for key, slug in (('pe_inputs.PE_ES', 'spain'), ('pe_inputs.PE_MX', 'mexico'), ('pe_inputs.PE_UK', 'united-kingdom'),
                      ('ez_inputs.PE_DE', 'germany'), ('ez_inputs.PE_FR', 'france'), ('ez_inputs.PE_NL', 'netherlands'), ('ez_inputs.PE_IT', 'italy')):
        try: add(key, worldperatio(slug), f'worldperatio.com/area/{slug} ETF P/E')
        except Exception as e: log(f'worldperatio {slug}: {e!r}'[:200])


@safe('ameco')
def amc():
    for var, key in (('AVGDGP', 'AMECO_GAP'), ('ZNAWRU', 'AMECO_NAWRU')):   # OVGD (only a units ratio) stays as frozen
        try: t = ameco(var, ['ESP', 'GBR', 'EA20'])
        except Exception as e: log(f'AMECO {var}: {e!r}'[:200]); continue
        for name, mod in (('Spain', 'es_inputs'), ('United Kingdom', 'uk_inputs'), ('Euro area', 'ez_inputs')):
            if mod == 'ez_inputs' and var == 'OVGD': continue
            row = next((v for n, v in t.items() if name in n), None)
            if row: add(f'{mod}.{key}', row, f'AMECO {var}', nd=5)
            else: log(f'AMECO {var}: no row for {name}')


# ================================================================ Phase 1 additions (Dec 2026)
# Mexico CPI, core and Banxico rate go into "series" (mode fill: new months only, history untouched).
# Everything else goes into OUT['extra']: candidate cycle signals and Outlook-panel context, not read by
# compass_tools / the builders yet. Entry: {key, group, country, label, unit, freq, source, last, data}.
OUT['extra'] = []
CC = {'US': 'USA', 'UK': 'GBR', 'ES': 'ESP', 'MX': 'MEX', 'EZ': 'EA20'}


def extra(key, data, group, country, label, unit, freq, source, nd=3):
    data = {k: round(float(v), nd) for k, v in data.items() if v is not None and not (isinstance(v, float) and math.isnan(v))}
    if not data:
        log(f'extra {key}: empty from {source}'); return
    OUT['extra'].append({'key': key, 'group': group, 'country': country, 'label': label, 'unit': unit, 'freq': freq,
                         'source': source, 'last': max(data), 'data': dict(sorted(data.items()))})


def yoy(d, lag=12):
    ks = sorted(d); out = {}
    for k in ks:
        y, m = int(k[:4]), int(k[5:7]); m0 = m - lag
        while m0 < 1: m0 += 12; y -= 1
        b = d.get(f'{y}-{m0:02d}')
        if b: out[k] = (d[k] / b - 1) * 100
    return out


def qkey(p):
    """'2026-Q3' or '2026-07' style -> 'YYYY-MM' (quarters by their first month)."""
    if '-Q' in p: y, q = p.split('-Q'); return f'{y}-{(int(q) - 1) * 3 + 1:02d}'
    return p[:7]


def eurostat_many(ds, params, dim):
    """Eurostat JSON-stat with one free dimension `dim` (besides time): {category: {period: value}}."""
    url = f'https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/{ds}'
    j = get(url, params=params + [('format', 'JSON'), ('lang', 'EN')]).json()
    ids, sizes = j['id'], j['size']
    stride, strides = 1, {}
    for d, s in reversed(list(zip(ids, sizes))): strides[d] = stride; stride *= s
    tinv = {v: k for k, v in j['dimension']['time']['category']['index'].items()}
    cinv = {v: k for k, v in j['dimension'][dim]['category']['index'].items()}
    out = {}
    for idx, v in j.get('value', {}).items():
        idx = int(idx)
        t = tinv[(idx // strides['time']) % sizes[ids.index('time')]]
        c = cinv[(idx // strides[dim]) % sizes[ids.index(dim)]]
        out.setdefault(c, {})[qkey(t)] = float(v)
    return out


def oecd_csv(flow, start, key='all', areas=None):
    """OECD SDMX as CSV. `key` narrows the query (much faster than 'all'); if the narrowed query fails, falls back
    to 'all' and filters on REF_AREA."""
    try:
        r = get(f'https://sdmx.oecd.org/public/rest/data/{flow}/{key}', params={'startPeriod': start, 'format': 'csvfilewithlabels'}, tries=2)
        df = pd.read_csv(io.StringIO(r.text), low_memory=False)
        if len(df): return df
        raise ValueError('no rows')
    except Exception as e:
        if key == 'all': raise
        log(f'OECD {flow} key {key}: {e!r}'[:160] + ' -> retrying with all')
        df = oecd_csv(flow, start)
        return df[df['REF_AREA'].isin(areas)] if areas else df


def sie_series(ids, start='2017-01-01'):
    token = os.environ.get('BANXICO_TOKEN')
    if not token: raise RuntimeError('BANXICO_TOKEN not set')
    end = dt.date.today().isoformat()
    for i in range(3):
        try:
            r = requests.get(f'https://www.banxico.org.mx/SieAPIRest/service/v1/series/{",".join(ids)}/datos/{start}/{end}',
                             headers={'Bmx-Token': token, 'Accept': 'application/json', **UA}, timeout=60)
            r.raise_for_status(); break
        except Exception:
            if i == 2: raise
            time.sleep(5 * (i + 1))
    out = {}
    for s in r.json()['bmx']['series']:
        d = {}
        for x in s.get('datos') or []:
            v = x['dato'].replace(',', '')
            if v in ('N/E', ''): continue
            dd, mm, yy = x['fecha'].split('/'); d[f'{yy}-{mm}-{dd}'] = float(v)
        out[s['idSerie']] = d
    return out


@safe('mx_banxico')
def mx_banxico():
    s = sie_series(['SP30578', 'SP74625', 'SF61745'])
    add('mx_inputs.CPI', {k[:7]: v for k, v in s['SP30578'].items() if k[:7] < CUR}, 'Banxico SIE SP30578 (INPC annual %)', 'fill', 3)
    core = {k[:7]: v for k, v in s['SP74625'].items()}
    add('mx_inputs.CORE', {k: v for k, v in yoy(core).items() if k < CUR}, 'Banxico SIE SP74625 (core INPC index), y/y', 'fill', 3)
    me = {}
    for k in sorted(s['SF61745']):
        if k[:7] < CUR: me[k[:7]] = s['SF61745'][k]          # last daily value of each month = month-end rate
    add('mx_inputs.POLICY', me, 'Banxico SIE SF61745 target rate, month end', 'fill', 2)


@safe('x_cli')
def x_cli():
    """OECD composite leading indicator (amplitude adjusted) + business and consumer confidence (OECD standardised)."""
    df = oecd_csv('OECD.SDD.STES,DSD_STES@DF_CLI,', '2018-01', 'USA+GBR+ESP+MEX+G4E+EA20.M.LI+BCICP+CCICP......',
                  ['USA', 'GBR', 'ESP', 'MEX', 'G4E', 'EA20'])
    df = df[(df['FREQ'] == 'M') & (df['ADJUSTMENT'] == 'AA') & (df['TRANSFORMATION'] == 'IX')]
    areas = {'US': 'USA', 'UK': 'GBR', 'ES': 'ESP', 'MX': 'MEX', 'EZ': 'G4E'}
    for c, a in areas.items():
        for meas, label, area in (('LI', 'OECD composite leading indicator (amplitude adjusted, 100 = trend)', a),
                                  ('BCICP', 'OECD business confidence (100 = long-term average)', 'EA20' if c == 'EZ' else a),
                                  ('CCICP', 'OECD consumer confidence (100 = long-term average)', 'EA20' if c == 'EZ' else a)):
            g = df[(df['REF_AREA'] == area) & (df['MEASURE'] == meas)]
            note = ' (Four big European economies)' if c == 'EZ' and meas == 'LI' else ''
            extra(f'{c}.{meas.lower()}', dict(zip(g['TIME_PERIOD'].astype(str).str[:7], g['OBS_VALUE'])),
                  'signal' if meas == 'LI' else 'outlook', c, label + note, 'index', 'M', f'OECD DF_CLI {area} {meas}')


@safe('x_spreads')
def x_spreads():
    for c, sid, label in (('US', 'BAMLH0A0HYM2', 'US high yield OAS'), ('US', 'BAMLC0A0CM', 'US investment grade OAS'),
                          ('US', 'BAA10Y', 'Moody\'s Baa corporate minus 10Y Treasury'), ('EZ', 'BAMLHE00EHYIOAS', 'Euro high yield OAS'),
                          ('MX', 'BAMLEMRLCRPILAOAS', 'Latin America EM corporate OAS'), ('MX', 'BAMLEMCBPIOAS', 'EM corporate OAS')):
        try: extra(f'{c}.spread_{sid.lower()}', fred(sid, '2018-01-01', avg=True), 'signal', c, label + ' (monthly average)', 'pp', 'M', f'FRED {sid}')
        except Exception as e: log(f'FRED {sid}: {e!r}'[:200])
    try: extra('US.nfci', fred('NFCI', '2018-01-01', avg=True), 'signal', 'US', 'Chicago Fed financial conditions (above 0 = tighter than average)', 'index', 'M', 'FRED NFCI')
    except Exception as e: log(f'FRED NFCI: {e!r}'[:200])


@safe('x_credit')
def x_credit():
    for sid, label in (('BUSLOANS', 'Bank C&I loans, y/y'), ('CONSUMER', 'Bank consumer loans, y/y'), ('REALLN', 'Bank real estate loans, y/y'),
                       ('TOTLL', 'Bank loans and leases, y/y')):
        try: extra(f'US.credit_{sid.lower()}', yoy(fred(sid, '2017-01-01', avg=True)), 'signal', 'US', label, '%', 'M', f'FRED {sid}, 12-month change')
        except Exception as e: log(f'FRED {sid}: {e!r}'[:200])
    for c, key, lab in (('EZ', 'BSI/M.U2.Y.U.A20T.A.I.U2.2240.Z01.A', 'Adjusted bank loans to firms, y/y'),
                        ('EZ', 'BSI/M.U2.Y.U.A20T.A.I.U2.2250.Z01.A', 'Adjusted bank loans to households, y/y'),
                        ('ES', 'BSI/M.ES.N.A.A20.A.I.U2.2240.Z01.A', 'Bank loans to firms, y/y'),
                        ('ES', 'BSI/M.ES.N.A.A20.A.I.U2.2250.Z01.A', 'Bank loans to households, y/y')):
        try: extra(f'{c}.credit_{"nfc" if "2240" in key else "hh"}', ecb(key), 'signal', c, lab, '%', 'M', f'ECB {key}')
        except Exception as e: log(f'ECB {key}: {e!r}'[:200])
    # Bank of England: 12-month growth of M4 lending to PNFCs and households (codes from Money and Credit, Oct 2026);
    # each code alone, since one bad code turns the whole IADB answer into an error page.
    for code, lab, k in (('LPMVWNU', 'M4 lending to private non-financial firms, y/y', 'credit_nfc'),
                         ('LPMVWNZ', 'M4 lending to households, y/y', 'credit_hh'),
                         ('LPMB62Q', 'M4 lending excl. intermediate OFCs, y/y', 'credit_m4lx')):
        try:
            url = ('https://www.bankofengland.co.uk/boeapps/database/_iadb-fromshowcolumns.asp?csv.x=yes&Datefrom=01/Jan/2018'
                   f'&Dateto=now&SeriesCodes={code}&CSVF=TN&UsingCodes=Y&VPD=Y&VFD=N')
            t = get(url).text
            if t.lstrip().startswith('<'): raise ValueError('IADB returned an HTML error page (code not found?)')
            df = pd.read_csv(io.StringIO(t))
            df['p'] = pd.to_datetime(df.iloc[:, 0], format='%d %b %Y').dt.strftime('%Y-%m')
            extra(f'UK.{k}', {p: float(v) for p, v in zip(df['p'], df.iloc[:, 1]) if pd.notna(v)}, 'signal', 'UK', lab, '%', 'M', f'Bank of England {code}')
        except Exception as e: log(f'BoE {code}: {e!r}'[:200])
    for c, cc in (('US', 'US'), ('UK', 'GB'), ('ES', 'ES'), ('MX', 'MX'), ('EZ', 'XM')):
        try: extra(f'{c}.credit_gdp', fred(f'Q{cc}PAM770A', '2015-01-01'), 'outlook', c, 'Credit to private non-financial sector, % of GDP (BIS)', '% GDP', 'Q', f'FRED/BIS Q{cc}PAM770A')
        except Exception as e: log(f'FRED Q{cc}PAM770A: {e!r}'[:200])


@safe('x_fiscal')
def x_fiscal():
    area = {'US': 'USA', 'UK': 'GBR', 'ES': 'ESP', 'MX': 'MEX', 'EZ': 'EURO'}
    got = {}
    for ind, k, lab, unit in (('GGXWDG_NGDP', 'debt', 'General government gross debt', '% GDP'),
                              ('GGXCNL_NGDP', 'balance', 'General government net lending/borrowing (deficit < 0)', '% GDP'),
                              ('GGXONLB_G01_GDP_PT', 'primary', 'General government primary balance', '% GDP'),
                              ('GGR_G01_GDP_PT', 'revenue', 'General government revenue', '% GDP'),
                              ('BCA_NGDPD', 'current_account', 'Current account balance', '% GDP')):
        vals = get(f'https://www.imf.org/external/datamapper/api/v1/{ind}').json().get('values', {}).get(ind, {})
        for c, a in area.items():
            d = {y: v for y, v in (vals.get(a) or {}).items() if int(y) >= 2015 and v is not None}
            got[(c, k)] = d
            extra(f'{c}.{k}', d, 'outlook', c, lab + ' (IMF WEO; future years are IMF forecasts)', unit, 'A', f'IMF DataMapper {ind} {a}', 2)
    for c in area:   # interest paid = primary balance - overall balance; as % of revenue
        pr, bal, rev = got.get((c, 'primary'), {}), got.get((c, 'balance'), {}), got.get((c, 'revenue'), {})
        it = {y: pr[y] - bal[y] for y in pr if y in bal}
        extra(f'{c}.interest', it, 'outlook', c, 'Net interest paid (primary minus overall balance)', '% GDP', 'A', 'IMF WEO, derived', 2)
        extra(f'{c}.interest_rev', {y: it[y] / rev[y] * 100 for y in it if rev.get(y)}, 'outlook', c, 'Net interest paid, % of revenue', '% revenue', 'A', 'IMF WEO, derived', 1)


@safe('x_demand')
def x_demand():
    """Where growth comes from: contributions to real GDP growth by spending component (pp)."""
    for sid, k, lab in (('DPCERY2Q224SBEA', 'consumption', 'Households'), ('A006RY2Q224SBEA', 'investment', 'Private investment incl. inventories'),
                        ('A014RY2Q224SBEA', 'inventories', 'of which inventories'), ('A822RY2Q224SBEA', 'government', 'Government'),
                        ('A019RY2Q224SBEA', 'net_exports', 'Net exports')):
        try: extra(f'US.contrib_{k}', fred(sid, '2018-01-01'), 'outlook', 'US', f'Contribution to GDP growth: {lab} (pp, annualised q/q)', 'pp', 'Q', f'FRED {sid}')
        except Exception as e: log(f'FRED {sid}: {e!r}'[:200])
    items = {'P31_S14_S15': ('consumption', 'Households'), 'P3_S13': ('government', 'Government'), 'P51G': ('investment', 'Fixed investment'),
             'P52_P53': ('inventories', 'Inventories and valuables'), 'P6': ('exports', 'Exports'), 'P7': ('imports', 'Imports (negative = drag)')}
    for c, geo in (('EZ', 'EA20'), ('ES', 'ES')):
        try:
            t = eurostat_many('namq_10_gdp', [('geo', geo), ('unit', 'CON_PPCH_PRE'), ('s_adj', 'SCA'), ('sinceTimePeriod', '2018-Q1')]
                              + [('na_item', n) for n in items], 'na_item')
            for n, (k, lab) in items.items():
                extra(f'{c}.contrib_{k}', t.get(n, {}), 'outlook', c, f'Contribution to GDP growth: {lab} (pp, q/q)', 'pp', 'Q', f'Eurostat namq_10_gdp {geo} {n}', 2)
            if 'P6' in t and 'P7' in t:
                extra(f'{c}.contrib_net_exports', {p: t['P6'][p] + t['P7'][p] for p in t['P6'] if p in t['P7']}, 'outlook', c,
                      'Contribution to GDP growth: Net exports (pp, q/q)', 'pp', 'Q', f'Eurostat namq_10_gdp {geo} P6+P7', 2)
        except Exception as e: log(f'Eurostat contributions {geo}: {e!r}'[:200])
    # UK (contributions) and Mexico (component growth rates) from OECD quarterly national accounts
    tr = {('S1M', 'P3'): ('consumption', 'Households'), ('S13', 'P3'): ('government', 'Government'), ('S1', 'P51G'): ('investment', 'Fixed investment'),
          ('S1', 'P5M'): ('inventories', 'Inventories'), ('S1', 'B11'): ('net_exports', 'Net exports'), ('S1', 'P6'): ('exports', 'Exports'), ('S1', 'P7'): ('imports', 'Imports')}
    try:
        df = oecd_csv('OECD.SDD.NAD,DSD_NAMAIN1@DF_QNA_EXPENDITURE_CONTRIB,', '2018-Q1', 'Q..GBR..........', ['GBR'])
        g = df[(df['REF_AREA'] == 'GBR') & (df['TRANSFORMATION'] == 'GO1')]
        for (sec, trn), (k, lab) in tr.items():
            h = g[(g['SECTOR'] == sec) & (g['TRANSACTION'] == trn)]
            if len(h): extra(f'UK.contrib_{k}', {qkey(str(p)): v for p, v in zip(h['TIME_PERIOD'], h['OBS_VALUE'])}, 'outlook', 'UK',
                             f'Contribution to GDP growth: {lab} (pp, q/q)', 'pp', 'Q', f'OECD QNA contributions GBR {sec} {trn}', 2)
    except Exception as e: log(f'OECD QNA contributions: {e!r}'[:200])
    try:
        df = oecd_csv('OECD.SDD.NAD,DSD_NAMAIN1@DF_QNA_EXPENDITURE_GROWTH_OECD,', '2018-Q1', 'Q..MEX..........', ['MEX'])
        g = df[(df['REF_AREA'] == 'MEX') & (df['TRANSFORMATION'] == 'G1')]
        for (sec, trn), (k, lab) in list(tr.items()) + [(('S1', 'B1GQ'), ('gdp', 'GDP'))]:
            h = g[(g['SECTOR'] == sec) & (g['TRANSACTION'] == trn)]
            if len(h): extra(f'MX.growth_{k}', {qkey(str(p)): v for p, v in zip(h['TIME_PERIOD'], h['OBS_VALUE'])}, 'outlook', 'MX',
                             f'Real growth: {lab} (% q/q, SA)', '%', 'Q', f'OECD QNA growth MEX {sec} {trn}', 2)
    except Exception as e: log(f'OECD QNA growth MEX: {e!r}'[:200])


@safe('x_sectors')
def x_sectors():
    """Where growth comes from: output by sector."""
    try: extra('US.ip', yoy(fred('INDPRO', '2017-01-01')), 'outlook', 'US', 'Industrial production, y/y', '%', 'M', 'FRED INDPRO, 12-month change')
    except Exception as e: log(f'FRED INDPRO: {e!r}'[:200])
    for cd, k, lab in (('ecy2', 'gva', 'Total GVA'), ('ecy3', 'agriculture', 'Agriculture'), ('ecy4', 'production', 'Production (industry, energy, water)'),
                       ('ecy6', 'manufacturing', 'Manufacturing'), ('ecy9', 'construction', 'Construction'), ('ecyc', 'services', 'Services')):
        try: extra(f'UK.out_{k}', yoy(ons(f'economy/grossdomesticproductgdp/timeseries/{cd}/mgdp', 'months')), 'outlook', 'UK',
                   f'Monthly output: {lab}, y/y', '%', 'M', f'ONS {cd.upper()}, 12-month change')
        except Exception as e: log(f'ONS {cd}: {e!r}'[:200])
    nace = {'A': 'Agriculture', 'B-E': 'Industry incl. energy', 'C': 'Manufacturing', 'F': 'Construction', 'G-I': 'Trade, transport, hospitality',
            'J': 'Information and communication', 'K': 'Finance', 'L': 'Real estate', 'M_N': 'Professional and support services',
            'O-Q': 'Public administration, education, health', 'R-U': 'Arts and other services', 'TOTAL': 'Total GVA'}
    for c, geo in (('EZ', 'EA20'), ('ES', 'ES')):
        try:
            t = eurostat_many('namq_10_a10', [('geo', geo), ('unit', 'CLV_PCH_SM'), ('s_adj', 'SCA'), ('na_item', 'B1G'), ('sinceTimePeriod', '2018-Q1')]
                              + [('nace_r2', n) for n in nace], 'nace_r2')
            for n, lab in nace.items():
                extra(f'{c}.out_{n.lower().replace("-", "_")}', t.get(n, {}), 'outlook', c, f'Gross value added: {lab}, y/y', '%', 'Q', f'Eurostat namq_10_a10 {geo} {n} CLV_PCH_SM', 2)
        except Exception as e: log(f'Eurostat namq_10_a10 {geo}: {e!r}'[:200])
        try: extra(f'{c}.ip', yoy(eurostat('sts_inpr_m', [('geo', geo), ('unit', 'I21'), ('s_adj', 'SCA'), ('nace_r2', 'B-D'), ('sinceTimePeriod', '2017-01')])),
                   'outlook', c, 'Industrial production, y/y', '%', 'M', f'Eurostat sts_inpr_m {geo} B-D, 12-month change')
        except Exception as e: log(f'Eurostat sts_inpr_m {geo}: {e!r}'[:200])
    try:   # Mexico output by activity: OECD quarterly national accounts, volume, SA, y/y from levels
        df = oecd_csv('OECD.SDD.NAD,DSD_NAMAIN1@DF_QNA_BY_ACTIVITY_OUTPUT,', '2017-Q1', 'Q..MEX..........', ['MEX'])
        g = df[(df['REF_AREA'] == 'MEX') & (df['TRANSACTION'] == 'B1G')]
        combos = g.groupby(['ADJUSTMENT', 'PRICE_BASE', 'UNIT_MEASURE', 'TRANSFORMATION']).size().to_dict() if len(g) else {}
        pick = next((k for k in [('Y', 'L', 'XDC', 'N'), ('Y', 'LR', 'XDC', 'N'), ('Y', 'Q', 'XDC', 'N')] if k in combos), None)
        if not pick: log(f'OECD QNA output MEX: no volume SA series; combos {list(combos)[:12]}'[:300]); return
        g = g[(g['ADJUSTMENT'] == pick[0]) & (g['PRICE_BASE'] == pick[1]) & (g['UNIT_MEASURE'] == pick[2]) & (g['TRANSFORMATION'] == pick[3])]
        acts = {'A': 'Agriculture', 'BTE': 'Industry incl. energy', 'C': 'Manufacturing', 'F': 'Construction', 'GTI': 'Trade, transport, hospitality',
                'GTU': 'Services', '_T': 'Total GVA'}
        for a, lab in acts.items():
            h = g[g['ACTIVITY'] == a]
            if len(h): extra(f'MX.out_{a.lower().strip("_")}', yoy({qkey(str(p)): v for p, v in zip(h['TIME_PERIOD'], h['OBS_VALUE'])}, 12), 'outlook', 'MX',
                             f'Gross value added: {lab}, y/y', '%', 'Q', f'OECD QNA output approach MEX {a}', 2)
            else: log(f'OECD QNA output MEX: no rows for {a}')
    except Exception as e: log(f'OECD QNA output MEX: {e!r}'[:200])


@safe('x_valuation')
def x_valuation():
    # multpl (S&P 500 P/E) is unreachable from GitHub runners since early Dec 2026: keep the same-method
    # worldperatio US ETF P/E alongside, for the Phase 2 decision on replacing the US P/E source.
    extra('US.pe_worldperatio', worldperatio('united-states'), 'signal', 'US', 'US equity P/E (worldperatio ETF method, same as ES/UK/MX/EZ)', 'x', 'M', 'worldperatio.com/area/united-states', 2)


if __name__ == '__main__':
    OUT['timing'] = {}
    steps = dict(us=us, us_market=us_market, es=es, mx=mx, uk=uk, ez=ez, pe=pe, ameco=amc, mx_banxico=mx_banxico, x_cli=x_cli,
                 x_spreads=x_spreads, x_credit=x_credit, x_fiscal=x_fiscal, x_demand=x_demand, x_sectors=x_sectors, x_valuation=x_valuation)
    for name, fn in steps.items():
        t0 = time.time(); fn(); OUT['timing'][name] = round(time.time() - t0)   # seconds per block, to spot slow sources
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'feed.json')
    with open(path, 'w') as f: json.dump(OUT, f, separators=(',', ':'))
    print(f"feed: {len(OUT['series'])} series, {len(OUT['extra'])} extra, {len(OUT['log'])} log lines -> {path}")

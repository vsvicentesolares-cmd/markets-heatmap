"""Temporary probe for compass Phase 1: checks each candidate source from GitHub Actions and writes
compass/probe_phase1.txt (reachability, series titles, first/last period, last value). Not used by the dashboard."""
import io, json, os, sys, time, traceback
import requests
import pandas as pd

UA = {'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) compass-feed/1.0 (github.com/vsvicentesolares-cmd/markets-heatmap)'}
BROWSER = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36'}
OUT = []
FRED_KEY = os.environ.get('FRED_API_KEY')
SIE_TOKEN = os.environ.get('BANXICO_TOKEN')


def p(*a):
    s = ' '.join(str(x) for x in a); print(s); OUT.append(s)


def get(url, params=None, headers=UA, timeout=60):
    return requests.get(url, params=params, headers=headers, timeout=timeout)


def check(label, fn):
    try: fn()
    except Exception as e: p(f'  FAIL {label}: {type(e).__name__}: {str(e)[:220]}')


def summary(label, d):
    if not d: p(f'  EMPTY {label}'); return
    ks = sorted(d); p(f'  OK {label}: {len(ks)} obs {ks[0]}..{ks[-1]} last={d[ks[-1]]}')


# ------------------------------------------------------------------ FRED
def fred(sid):
    if FRED_KEY:
        r = get('https://api.stlouisfed.org/fred/series/observations',
                {'series_id': sid, 'api_key': FRED_KEY, 'file_type': 'json', 'observation_start': '2015-01-01'})
        r.raise_for_status()
        d = {o['date'][:7]: float(o['value']) for o in r.json()['observations'] if o['value'] not in ('.', '')}
        t = get('https://api.stlouisfed.org/fred/series', {'series_id': sid, 'api_key': FRED_KEY, 'file_type': 'json'}).json()
        title = t.get('seriess', [{}])[0].get('title', '?') + ' | ' + t.get('seriess', [{}])[0].get('frequency_short', '?')
    else:
        r = get(f'https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd=2015-01-01'); r.raise_for_status()
        df = pd.read_csv(io.StringIO(r.text)); df = df[pd.to_numeric(df.iloc[:, 1], errors='coerce').notna()]
        d = {str(a)[:7]: float(b) for a, b in zip(df.iloc[:, 0], df.iloc[:, 1])}; title = '(csv, no title)'
    summary(f'{sid} [{title}]', d)


FRED_IDS = {
    'spreads': ['BAMLH0A0HYM2', 'BAMLC0A0CM', 'BAMLHE00EHYIOAS', 'BAMLEMCBPIOAS', 'BAMLEMRLCRPILAOAS', 'NFCI'],
    'us credit': ['TOTLL', 'BUSLOANS', 'CONSUMER', 'REALLN'],
    'BIS credit to private non-fin (FRED)': ['QUSPAM770A', 'QGBPAM770A', 'QESPAM770A', 'QMXPAM770A', 'QXMPAM770A',
                                             'QUSPAMXDCA', 'QGBPAMXDCA', 'QESPAMXDCA', 'QMXPAMXDCA', 'QXMPAMXDCA'],
    'OECD CLI on FRED': ['USALOLITOAASTSAM', 'GBRLOLITOAASTSAM', 'ESPLOLITOAASTSAM', 'MEXLOLITOAASTSAM', 'EA19LOLITOAASTSAM'],
    'US GDP contributions + IP': ['DPCERY2Q224SBEA', 'A006RY2Q224SBEA', 'A019RY2Q224SBEA', 'A822RY2Q224SBEA', 'A014RY2Q224SBEA', 'INDPRO'],
    'Mexico activity on FRED': ['MEXPROINDMISMEI', 'MEXRECDM'],
}


# ------------------------------------------------------------------ OECD CLI
def oecd_cli():
    url = 'https://sdmx.oecd.org/public/rest/data/OECD.SDD.STES,DSD_STES@DF_CLI,/all'
    r = get(url, {'startPeriod': '2025-06', 'format': 'csvfilewithlabels'}, timeout=120); r.raise_for_status()
    df = pd.read_csv(io.StringIO(r.text))
    p(f'  OK OECD DF_CLI: {len(df)} rows, columns {list(df.columns)[:24]}')
    areas = df[df['REF_AREA'].isin(['USA', 'GBR', 'ESP', 'MEX', 'EA20', 'EA19', 'G4E', 'EA'])]
    dims = [c for c in ['MEASURE', 'UNIT_MEASURE', 'ADJUSTMENT', 'TRANSFORMATION', 'METHODOLOGY', 'ACTIVITY', 'TIME_HORIZ'] if c in df.columns]
    for key, g in areas.groupby(['REF_AREA'] + dims):
        g = g.sort_values('TIME_PERIOD'); p(f'    {key} -> {g["TIME_PERIOD"].iloc[-1]} = {g["OBS_VALUE"].iloc[-1]}')
    p(f'    areas in file: {sorted(df["REF_AREA"].unique())[:80]}')


# ------------------------------------------------------------------ IMF
def imf():
    for ind in ['GGXWDG_NGDP', 'GGXCNL_NGDP', 'GGXONLB_NGDP', 'GGR_NGDP', 'BCA_NGDPD']:
        r = get(f'https://www.imf.org/external/datamapper/api/v1/{ind}', timeout=90); r.raise_for_status()
        vals = r.json().get('values', {}).get(ind, {})
        keys = [k for k in vals if k in ('USA', 'GBR', 'ESP', 'MEX') or 'EU' in k or k.startswith('EA')]
        for k in keys:
            d = vals[k]; p(f'  OK IMF {ind} {k}: 2024={d.get("2024")} 2025={d.get("2025")} 2026={d.get("2026")} 2027={d.get("2027")} last={max(d)}')


# ------------------------------------------------------------------ Eurostat
def eurostat(ds, params, label):
    r = get(f'https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/{ds}', params + [('format', 'JSON'), ('lang', 'EN')], timeout=120)
    if r.status_code != 200: p(f'  FAIL {label}: HTTP {r.status_code} {r.text[:200]}'); return
    j = r.json(); dims = j['id']; size = j['size']
    ti = j['dimension']['time']['category']['index']; inv = {v: k for k, v in ti.items()}
    p(f'  OK {label}: dims {dict(zip(dims, size))}, {len(j["value"])} values, last time {max(ti, key=ti.get)}')
    # last value of each non-time series
    other = [d for d in dims if d != 'time']
    cats = {d: {v: k for k, v in j['dimension'][d]['category']['index'].items()} for d in other}
    stride = 1; strides = {}
    for d, s in reversed(list(zip(dims, size))): strides[d] = stride; stride *= s
    last = {}
    for idx, v in j['value'].items():
        idx = int(idx); t = (idx // strides['time']) % size[dims.index('time')]
        key = tuple(cats[d][(idx // strides[d]) % size[dims.index(d)]] for d in other if size[dims.index(d)] > 1)
        if key not in last or t > last[key][0]: last[key] = (t, v)
    for key, (t, v) in sorted(last.items())[:40]: p(f'    {key} {inv[t]} = {v}')


# ------------------------------------------------------------------ ECB
def ecb(key):
    r = get(f'https://data-api.ecb.europa.eu/service/data/{key}', {'format': 'csvdata', 'startPeriod': '2025-06'}, timeout=90)
    if r.status_code != 200: p(f'  FAIL ECB {key}: HTTP {r.status_code}'); return
    df = pd.read_csv(io.StringIO(r.text))
    for k, g in df.groupby('KEY'):
        title = g['TITLE'].iloc[0] if 'TITLE' in g else ''
        p(f'  OK ECB {k} [{title}] {g["TIME_PERIOD"].iloc[-1]} = {g["OBS_VALUE"].iloc[-1]}')


# ------------------------------------------------------------------ ONS
def ons(path):
    r = get(f'https://www.ons.gov.uk/{path}/data', timeout=60)
    if r.status_code != 200: p(f'  FAIL ONS {path}: HTTP {r.status_code}'); return
    j = r.json(); t = j.get('description', {}).get('title'); cdid = j.get('description', {}).get('cdid')
    for kind in ('months', 'quarters'):
        rows = j.get(kind) or []
        if rows: p(f'  OK ONS {cdid} [{t}] {kind}: {len(rows)} obs, last {rows[-1]["date"]} = {rows[-1]["value"]}')


# ------------------------------------------------------------------ BoE
def boe(codes):
    url = ('https://www.bankofengland.co.uk/boeapps/database/_iadb-fromshowcolumns.asp?csv.x=yes&Datefrom=01/Jan/2025'
           f'&Dateto=now&SeriesCodes={",".join(codes)}&CSVF=TT&UsingCodes=Y&VPD=Y&VFD=N')
    r = get(url, headers=BROWSER, timeout=60)
    p(f'  BoE HTTP {r.status_code}; first 1200 chars:'); p('    ' + r.text[:1200].replace('\n', '\n    '))


# ------------------------------------------------------------------ Banxico SIE
def sie(ids):
    if not SIE_TOKEN: p('  SKIP Banxico SIE: no BANXICO_TOKEN'); return
    h = {'Bmx-Token': SIE_TOKEN, 'Accept': 'application/json', **UA}
    r = get(f'https://www.banxico.org.mx/SieAPIRest/service/v1/series/{",".join(ids)}/datos/2025-06-01/2026-12-31', headers=h, timeout=60)
    if r.status_code != 200: p(f'  FAIL SIE HTTP {r.status_code} {r.text[:200]}'); return
    for s in r.json()['bmx']['series']:
        dat = s.get('datos') or []
        p(f'  OK SIE {s["idSerie"]} [{s.get("titulo")}] ' + (f'{len(dat)} obs, last {dat[-1]["fecha"]} = {dat[-1]["dato"]}' if dat else 'NO DATA'))


# ------------------------------------------------------------------ US valuation alternatives
def valuation():
    for label, url, hdr in [('multpl (default UA)', 'https://www.multpl.com/s-p-500-pe-ratio/table/by-month', UA),
                            ('multpl (browser UA)', 'https://www.multpl.com/s-p-500-pe-ratio/table/by-month', BROWSER),
                            ('S&P DJI eps xlsx', 'https://www.spglobal.com/spdji/en/documents/additional-material/sp-500-eps-est.xlsx', BROWSER),
                            ('worldperatio US', 'https://worldperatio.com/area/united-states/', UA),
                            ('worldperatio S&P 500', 'https://worldperatio.com/index/sp-500/', UA)]:
        try:
            r = get(url, headers=hdr, timeout=60)
            p(f'  {label}: HTTP {r.status_code}, {len(r.content)} bytes, type {r.headers.get("content-type")}')
            if 'worldperatio' in url and r.status_code == 200:
                import re
                m = re.findall(r'P/E Ratio[^0-9]{0,80}([0-9]+\.[0-9]+)', r.text)[:5]; p(f'    P/E matches: {m}')
            if url.endswith('.xlsx') and r.status_code == 200:
                x = pd.read_excel(io.BytesIO(r.content), sheet_name=None, header=None)
                for name, df in list(x.items())[:3]: p(f'    sheet {name}: {df.shape}'); p('    ' + df.head(12).to_string()[:1500].replace('\n', '\n    '))
        except Exception as e:
            p(f'  FAIL {label}: {type(e).__name__}: {str(e)[:200]}')


if __name__ == '__main__':
    p(f'probe run {time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())}  FRED key: {bool(FRED_KEY)}  SIE token: {bool(SIE_TOKEN)}')
    for grp, ids in FRED_IDS.items():
        p(f'== FRED: {grp}')
        for sid in ids: check(sid, lambda sid=sid: fred(sid))
    p('== OECD CLI'); check('oecd', oecd_cli)
    p('== IMF DataMapper'); check('imf', imf)
    p('== Eurostat')
    for g in ('EA20', 'ES'):
        check(f'namq_10_gdp contributions {g}', lambda g=g: eurostat('namq_10_gdp', [('geo', g), ('unit', 'CON_PPCH_PRE'), ('s_adj', 'SCA'), ('sinceTimePeriod', '2025-Q1')], f'namq_10_gdp CON_PPCH_PRE {g}'))
        check(f'namq_10_a10 {g}', lambda g=g: eurostat('namq_10_a10', [('geo', g), ('unit', 'CLV_PCH_PRE'), ('s_adj', 'SCA'), ('na_item', 'B1G'), ('sinceTimePeriod', '2025-Q1')], f'namq_10_a10 CLV_PCH_PRE {g}'))
        check(f'sts_inpr_m {g}', lambda g=g: eurostat('sts_inpr_m', [('geo', g), ('unit', 'I21'), ('s_adj', 'SCA'), ('nace_r2', 'B-D'), ('sinceTimePeriod', '2025-06')], f'sts_inpr_m I21 B-D {g}'))
        check(f'ei_bsco_m {g}', lambda g=g: eurostat('ei_bssi_m_r2', [('geo', g), ('s_adj', 'SA'), ('sinceTimePeriod', '2025-06')], f'ei_bssi_m_r2 (ESI) {g}'))
    p('== ECB bank lending')
    for k in ['BSI/M.U2.Y.U.A20T.A.I.U2.2240.Z01.A', 'BSI/M.U2.Y.U.A20T.A.I.U2.2250.Z01.A',
              'BSI/M.ES.N.A.A20.A.I.U2.2240.Z01.A', 'BSI/M.ES.N.A.A20.A.I.U2.2250.Z01.A', 'BSI/M.ES.Y.U.A20T.A.I.U2.2240.Z01.A']:
        check(k, lambda k=k: ecb(k))
    p('== ONS monthly GDP by sector (mgdp) and expenditure components (qna)')
    for cd in ['ecy2', 'ecy3', 'ecy4', 'ecy5', 'ecy6', 'ecyx', 'ecyw', 'ecyv', 'ecyu', 'l2kq', 'l2kx', 's2kl', 'l2n8']:
        check(cd, lambda cd=cd: ons(f'economy/grossdomesticproductgdp/timeseries/{cd}/mgdp'))
    for cd in ['abjr', 'nmry', 'npqx', 'ikbk', 'ikbl', 'abmi', 'ihyq']:
        check(cd, lambda cd=cd: ons(f'economy/grossdomesticproductgdp/timeseries/{cd}/qna'))
    p('== Bank of England lending'); check('boe', lambda: boe(['LPMVQJU', 'LPMVZRE', 'LPMVZRJ', 'LPMB4B3', 'LPMVWYH', 'LPMBC57', 'LPMB8GE']))
    p('== Banxico SIE'); check('sie', lambda: sie(['SF61745', 'SP1', 'SP30578', 'SP74665', 'SP74625', 'SP30577', 'SF43718']))
    p('== US valuation'); valuation()
    open(os.path.join(os.path.dirname(__file__), 'probe_phase1.txt'), 'w').write('\n'.join(OUT) + '\n')

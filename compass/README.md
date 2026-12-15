# Economic Cycle Compass data

Feeds the dashboard at https://claude.ai/artifact/QZMmGTpZ3zdeEPfkDN1wqo (US, Spain, UK, Mexico, euro area; 18 indicators a month since 2019).

- `raw/` frozen inputs collected by hand up to Oct 2026 (sources noted in each file).
- `fetch_compass.py` runs in GitHub Actions (`.github/workflows/compass.yml`, 3rd and 18th of each month) and writes `feed.json`: FRED, Eurostat, ECB, ONS, Bank of England, AMECO, Yahoo month-end closes, worldperatio P/E (all five markets) and the OECD leading indicator (signal 14).
  Since Dec 2026 it also fills Mexico CPI, core CPI and the Banxico target rate from Banxico SIE (needs the `BANXICO_TOKEN` secret), and writes an `extra` block that the build does not use yet (Phase 1 of the Outlook work):
  - candidate cycle signals: OECD leading indicator (euro area = OECD "four big European economies"), ICE BofA credit spreads and Chicago Fed NFCI (FRED; ICE history on FRED starts Dec 2023), bank lending growth (FRED H.8, ECB BSI, Bank of England M4 lending);
  - Outlook context: OECD business and consumer confidence, BIS private credit / GDP, IMF WEO and Fiscal Monitor debt, deficit, primary balance, revenue and derived interest burden, current account, GDP contributions by spending component (BEA, Eurostat, OECD QNA for the UK; component growth rates for Mexico) and output by sector (ONS monthly GDP, Eurostat value added and industrial production, OECD output approach for Mexico, US industrial production).
  Each entry: `{key: "<CC>.<name>", group: signal|outlook, country, label, unit, freq: M|Q|A, source, last, data}`; `timing` records seconds per source block.
- `compass_tools.py prep|build` applies feed + manual entries over `raw/`, runs the five builders (`build_*.py`), `build_cds.py` and `build_outlook.py` (the dashboard's Outlook panel: `compass_outlook.json` from the feed's `extra` block, spreads in bp, US fixed investment derived) and checks the result; `prep` also lists the extra series. Manual entries (PMIs, Spain/UK CPI, GDP flashes, CDS) live in the dashboard's database (`inputs/manual`) and are filled by the Claude scheduled task.
- `snapshot/` the published data used to flag large revisions to older months; refreshed 15 Dec 2026 when the US P/E source and the INEGI GDP revision changed history (previous reference: 16 Nov 2026).
- `run_engine.mjs` prints each country's latest phase using the same engine as the page (`phase_engine.js`, a copy of the dashboard's `phases` calc: keep the two identical).
- Signals (Dec 2026): 14 votes plus the activity clock (3 votes). Signal 14 is the OECD composite leading indicator (`raw/cli_inputs.py`, refreshed by the feed as `cli_inputs.<CC>`), chosen after a 2019-2026 test in which it called the direction of GDP growth six months ahead 60% of the time; bank credit growth (44%, lagging) and US financial conditions (US only) stay as Outlook data in the feed's `extra` block. The US P/E is the worldperatio US ETF P/E (`pe_inputs.PE_US`, EPS = S&P 500 / P/E) like the other countries; multpl is no longer used.

Local test: `python3 compass_tools.py build --manual manual.json --out out`.

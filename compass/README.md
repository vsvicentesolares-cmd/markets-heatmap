# Economic Cycle Compass data

Feeds the dashboard at https://claude.ai/artifact/QZMmGTpZ3zdeEPfkDN1wqo (US, Spain, UK, Mexico, euro area; 17 indicators a month since 2019).

- `raw/` frozen inputs collected by hand up to Oct 2026 (sources noted in each file).
- `fetch_compass.py` runs in GitHub Actions (`.github/workflows/compass.yml`, 3rd and 18th of each month) and writes `feed.json`: FRED, Eurostat, ECB, ONS, Bank of England, AMECO, Yahoo month-end closes, multpl and worldperatio P/E.
  Since Dec 2026 it also fills Mexico CPI, core CPI and the Banxico target rate from Banxico SIE (needs the `BANXICO_TOKEN` secret), and writes an `extra` block that the build does not use yet (Phase 1 of the Outlook work):
  - candidate cycle signals: OECD leading indicator (euro area = OECD "four big European economies"), ICE BofA credit spreads and Chicago Fed NFCI (FRED; ICE history on FRED starts Dec 2023), bank lending growth (FRED H.8, ECB BSI, Bank of England M4 lending), worldperatio US P/E (multpl is unreachable from Actions);
  - Outlook context: OECD business and consumer confidence, BIS private credit / GDP, IMF WEO and Fiscal Monitor debt, deficit, primary balance, revenue and derived interest burden, current account, GDP contributions by spending component (BEA, Eurostat, OECD QNA for the UK; component growth rates for Mexico) and output by sector (ONS monthly GDP, Eurostat value added and industrial production, OECD output approach for Mexico, US industrial production).
  Each entry: `{key: "<CC>.<name>", group: signal|outlook, country, label, unit, freq: M|Q|A, source, last, data}`; `timing` records seconds per source block.
- `compass_tools.py prep|build` applies feed + manual entries over `raw/`, runs the five builders (`build_*.py`) and checks the result; `prep` also lists the extra series. Manual entries (PMIs, Spain/UK CPI, GDP flashes, CDS) live in the dashboard's database (`inputs/manual`) and are filled by the Claude scheduled task.
- `snapshot/` the published data as of 16 Nov 2026, used to flag large revisions to older months.
- `run_engine.mjs` prints each country's latest phase using the same engine as the page (`phase_engine.js`).

Local test: `python3 compass_tools.py build --manual manual.json --out out`.

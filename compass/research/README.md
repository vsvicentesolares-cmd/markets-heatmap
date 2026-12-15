# US cycle-measurement prototype (Dec 2026, research only)

Question: is there a less arbitrary way to say where the US is in the cycle than the compass's hand-set votes?

- `fetch_us.py` (run by `.github/workflows/research-cycle.yml` on this branch): FRED history 1985-2026, latest vintage (`us_data.csv`) and first releases from ALFRED (`us_first.csv`).
- `us_prototype.py`: reference phases (CBO output gap; second check: HP trend of real GDP), a real-time activity index (first principal component of the NBER coincident series, one-sided HP level), walk-forward logistic models for "activity falls vs trend in 6/12 months" and "NBER recession within 12 months", and scores against today's compass and the OECD leading indicator. Results in `us_results.json`, monthly panel in `us_panel.csv`, chart `us_cycle_prototype.png` (`chart.py`).

Main findings: the four-phase label is fuzzy even ex post (the two reference definitions agree on 46% of months, on direction 78%); no estimate (compass, prototype, OECD CLI) gets the label right much more than a third to a half of the time against an independent reference. Forward probabilities have measurable skill: activity falling vs trend in 6 months AUC 0.71 (all leading indicators), recession within 12 months AUC 0.83 (yield curve), with the 2023-24 false alarm.

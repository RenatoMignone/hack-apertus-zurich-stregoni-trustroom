# Tool execution

- [`registry.py`](registry.py) defines which tools Apertus can see and validates arguments against the authenticated ledger. The module list also sets the order of tools in the routing prompt.
- [`execution.py`](execution.py) is the shared entry point for chat, widget refresh, and engine evaluation. `run_tool` returns a model result and display blocks with the relevant booking links.
- [`charts.py`](charts.py) handles chart type names, equal-width histogram bins and grouping smaller categories into **Other**. `create_widget` lets Apertus select a chart, booking filters and optional chart settings. The trusted renderer maps histograms to transaction-count bars for the ti&m dashboard.
- The feature modules cover daily balances, goals, household budgets, spending patterns, merchants, mortgages, account overviews, and payments. Shared calculations belong in [`../banking/`](../banking/). The document tool is implemented in [`../documents/analysis.py`](../documents/analysis.py).

To add a feature tool, extend the closest module's `TOOL_DEFS` and `run`. If a new module is needed, add it to the registry explicitly. Dashboard previews go through the same validation, and the actual save runs through [`../web/widgets.py`](../web/widgets.py).

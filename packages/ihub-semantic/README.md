# ihub-semantic

The semantic catalog owns the catalog schema, authoring workflow, SQL compilation,
source adapters and modeling workflow evaluation. Install the `azure-sql` extra
to connect to SQL Server using ODBC. The default SQLite walkthrough is self-contained.

A `Model` represents one published version or draft. Editors submit proposals to
`store.py`. Validation and review precede publication. The planner produces a
typed plan and the compiler resolves its dataset, field and relationship references.
`runtime.py` executes that SQL through the selected source and records a trace.

The public ClinVar snapshot and the modeling evaluation cases ship inside the wheel.
The source databases, catalog history and credentials belong to the deployment.
See the repository README for profile setup and the end-to-end walkthrough.

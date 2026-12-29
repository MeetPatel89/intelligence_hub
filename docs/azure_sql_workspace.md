# Build a catalog from your Azure SQL queries

The `blank` profile connects to an existing Azure SQL database and starts at catalog version 0. You create domains, datasets, relationships, value sets and examples through the UI. Its authoring history is stored in `data/blank/catalog.db` on the machine running the backend.

Leaving `CATALOG_PROFILE` unset, empty (`CATALOG_PROFILE=`), or containing only whitespace selects this same blank workspace. If `CATALOG_SOURCE` is unset, the blank workspace uses `azure-sql`. Existing authoring history in `data/blank/catalog.db` is preserved; use a new `CATALOG_DATA_DIR` for a separate catalog or reset the catalog through the UI to start over.

## Configure the connection

Run commands from the repository root. This workspace already has Microsoft ODBC Driver 18 and Azure CLI installed. Install the Python dependencies and copy the connection template.

```bash
uv sync --package catalog-app --extra azure-sql
cp .env.example .env
```

Plain `uv sync --frozen` includes Azure SQL support and the root development
tools. The app requires `azure-identity`, `pyodbc` and their dependencies for
its default source. The `--extra azure-sql` flag remains a compatibility alias
for earlier commands. Use `uv sync --frozen --all-packages --all-extras` to
include every workspace integration. The application-only command above can
remove root development tools.
[Dependency selection](workspace.md#choose-dependencies-when-syncing)

Edit `.env` with your actual server, database and tenant.

```dotenv
CATALOG_PROFILE=blank
CATALOG_SOURCE=azure-sql
CATALOG_SOURCE_SCHEMA=dbo
CATALOG_AZURE_AUTH=cli
CATALOG_AZURE_SERVER=tcp:your-server.database.windows.net,1433
CATALOG_AZURE_DATABASE=your-database
CATALOG_AZURE_TENANT_ID=00000000-0000-0000-0000-000000000000
```

| Setting | Purpose |
| --- | --- |
| `CATALOG_PROFILE=blank` | Creates an empty authoring workspace for an existing database. |
| `CATALOG_SOURCE=azure-sql` | Selects the SQL Server adapter and T-SQL execution. |
| `CATALOG_SOURCE_SCHEMA` | Limits discovery and physical table references to one schema. The fixture uses `dbo`. |
| `CATALOG_AZURE_AUTH` | Who signs in. A person: `cli` uses the Entra identity signed in through Azure CLI, and `browser` signs in through a Microsoft browser window without Azure CLI. The app itself: `service-principal` or `managed-identity`, [described below](#sign-in-as-the-app-itself-a-service-principal-or-a-managed-identity). `dsn` hands `CATALOG_SOURCE_DSN` to the ODBC driver. |
| `CATALOG_AZURE_SERVER` | Azure SQL server address, including port 1433. |
| `CATALOG_AZURE_DATABASE` | Database containing your loaded tables. |
| `CATALOG_AZURE_TENANT_ID` | Entra directory issuing the SQL access token. Use the database's tenant when signing in as a guest. |
| `CATALOG_AZURE_CLIENT_ID`, `CATALOG_AZURE_REDIRECT_URI` | Optional public client and redirect URI for browser sign-in. The redirect defaults to `http://localhost:8400`. |
| `CATALOG_DATA_DIR` | Optional base directory for local catalog files. The blank profile appends `/blank/catalog.db`. |
| `CATALOG_STORE` and `CATALOG_STORE_*` | Optional. Keep the catalog, runs and conversations in a PostgreSQL or Azure SQL database instead of local files. [Where the app keeps its state](../apps/catalog/README.md#where-the-app-keeps-its-state) |

The backend reads the repository-root `.env` automatically, including when started from another directory. Exported environment variables take precedence. Restart the backend after changing settings. `.env` is ignored by Git, and `.env.example` contains placeholders.

The file holds connection settings. Microsoft handles your password and MFA during sign-in. Azure CLI manages its local token cache under its user configuration directory, normally `~/.azure`. The backend and CLI must run under the same OS user with the same `AZURE_CONFIG_DIR`, if you set one. Choose your account in the Microsoft sign-in window.

Use a separate `CATALOG_DATA_DIR` for each target database so each database has its own semantic definitions and history. With `CATALOG_STORE=azure-sql` the definitions and history are tables in the store's database instead: give each target database its own `CATALOG_STORE_SCHEMA`. The store can be the source's server or another one. The app creates and writes only inside that schema, and the account needs the right to create it. `uv run catalog store copy --from data/blank` brings a workspace that began in local files.

Install ODBC Driver 18 or 17 and the Azure CLI for the host operating system. The catalog uses Driver 18 when both are installed. It runs the `az` executable found on the service account's PATH; on Windows it runs `az.cmd` through `cmd.exe`. Browser sign-in does not need Azure CLI. Verify the installation with `az version`. [Microsoft Azure CLI installation](https://learn.microsoft.com/en-us/cli/azure/install-azure-cli) · [ODBC Driver 18 installation](https://learn.microsoft.com/en-us/sql/connect/odbc/download-odbc-driver-for-sql-server)

## Complete Microsoft sign-in and MFA

On a desktop with a browser available to the backend's OS environment, run the login command.

```bash
uv run --package catalog-app --extra azure-sql catalog login
```

Azure CLI launches Microsoft sign-in in the browser. Select your account and complete the MFA challenge required by your organization. An existing Microsoft session can reduce the number of prompts. The command requests the Azure SQL scope and uses the tenant from `.env`. It permits identities that have database access without an Azure subscription. [Microsoft interactive sign-in documentation](https://learn.microsoft.com/en-us/cli/azure/authenticate-azure-cli-interactively)

For an SSH session, remote workspace or a machine where a browser cannot open, use device-code sign-in.

```bash
uv run --package catalog-app --extra azure-sql catalog login --device-code
```

The terminal displays a Microsoft URL and a temporary code. Open that URL in your browser, enter the code, choose your account and complete MFA. Keep the terminal command running until it reports success. This associates the CLI session on the backend machine with the identity you authenticated in the browser. Your tenant's Conditional Access policy must allow this flow. If it requires browser sign-in from a compliant device, run the backend and CLI in that permitted environment.

The `login` command initiates the browser flow. After sign-in, the app uses `AzureCliCredential` to request a SQL access token for each new physical database connection. The driver receives that token in its connection attributes. SQLAlchemy reuses established connections and requests another token when opening a replacement connection. If your Entra session requires fresh interaction, the app reports an authentication error with the login command to run again. [Azure CLI credential documentation](https://learn.microsoft.com/en-us/python/api/azure-identity/azure.identity.azureclicredential) · [SQLAlchemy access-token connections](https://docs.sqlalchemy.org/en/20/dialects/mssql.html#connecting-to-databases-with-access-tokens)

### Sign in through the browser without Azure CLI

Where Azure CLI sign-in is blocked or unavailable, select browser sign-in. The app opens a Microsoft sign-in window on the backend machine the first time it needs a SQL token. `catalog login` does the same ahead of time. This mode does not use device codes.

```dotenv
CATALOG_AZURE_AUTH=browser
CATALOG_AZURE_TENANT_ID=00000000-0000-0000-0000-000000000000
# Optional: your organization's registered public client and its redirect URI.
# CATALOG_AZURE_CLIENT_ID=
# CATALOG_AZURE_REDIRECT_URI=http://localhost:8400
```

Without `CATALOG_AZURE_CLIENT_ID`, the Azure Identity library uses its built-in public client and a localhost callback. Tokens persist in an encrypted MSAL cache named `intelligence-hub-azure-sql`. The signed-in account is recorded in `%LOCALAPPDATA%\intelligence-hub\azure-sql-<hash>.json` on Windows and `~/intelligence-hub/` elsewhere, so a restart signs in silently until Microsoft requires new interaction. If a prompt fails or is closed, requests waiting behind it fail at once instead of opening more windows; retry the action to sign in again. Run the backend in a desktop session that can open a browser. The encrypted cache uses DPAPI on Windows and the keychain on macOS. On Linux it requires libsecret; use CLI sign-in where that is unavailable. [Interactive browser credential](https://learn.microsoft.com/en-us/python/api/azure-identity/azure.identity.interactivebrowsercredential)

### Sign in as the app itself: a service principal or a managed identity

A container has no Azure CLI session and no browser, so nobody can sign in
to it as a person. There the app signs in as itself, and Microsoft Entra
handles it in two steps:

1. **Entra authenticates.** The app proves to Entra who it is, and Entra
   gives it an access token for Azure SQL that lasts about an hour.
2. **The database authorizes.** The app opens each new connection with that
   token. Azure SQL checks the token, finds the database user that was
   created for the identity and applies that user's grants.

The database is never shown a password or a secret, and no credential is
written into a connection string: the app builds the string from the server
and database names alone. What differs between the two identities is only
how step 1 is proved.

| | Where it runs | What proves who the app is |
| --- | --- | --- |
| `CATALOG_AZURE_AUTH=service-principal` | Anywhere outside Azure: your machine, a pipeline, another cloud | A client secret, or a certificate and its private key |
| `CATALOG_AZURE_AUTH=managed-identity` | An Azure resource (Container Apps, App Service, a virtual machine) | Nothing you keep: Azure answers for the resource |

Use a service principal on your own machine and a managed identity in
production. The database is set up for both in the same way, with a user
named after the identity.

| Setting | Purpose |
| --- | --- |
| `CATALOG_AZURE_SERVER`, `CATALOG_AZURE_DATABASE` | The server, with port 1433, and the database. Both modes. |
| `CATALOG_AZURE_TENANT_ID` | Service principal: the directory (tenant) ID of the app registration. |
| `CATALOG_AZURE_CLIENT_ID` | Service principal: the application (client) ID. Managed identity: optional, the client ID of a user-assigned identity; without it the resource's own (system-assigned) identity signs in. |
| `CATALOG_AZURE_CLIENT_SECRET` | Proof by secret: the secret's value, not its ID. |
| `CATALOG_AZURE_CLIENT_CERTIFICATE` | Proof by certificate: the path of the certificate's file. |
| `CATALOG_AZURE_CLIENT_KEY` | The path of the private key, when it is a file of its own. |
| `CATALOG_AZURE_CLIENT_KEY_PASSWORD` | The password of an encrypted key or `.pfx`. |

A service principal has exactly one proof. A secret together with a
certificate, or neither, stops `catalog serve` at its start with the name of
the setting to change, as does a file that cannot be read or a key that is
not the certificate's.

#### A service principal

1. In the tenant of the SQL server, register an application (Microsoft Entra
   ID, App registrations, New registration). Keep its application (client) ID
   and its directory (tenant) ID.
2. Give it a proof, under Certificates & secrets.

   **A client secret.** New client secret, then keep the secret's value. It
   has an expiry date: note it. The app sends the secret to Entra each time
   it asks for a token.

   **A certificate**, the stronger proof: the private key stays on your
   machine, and the app sends Entra only a signature made with it. Make a
   key and a self-signed certificate in `certs/` at the repository root,
   which git ignores, then upload `certs/app.crt` under Certificates. The
   key must be RSA.

   ```bash
   openssl req -x509 -newkey rsa:2048 -sha256 -days 365 -nodes \
       -subj "/CN=intelligence-hub-catalog" -keyout certs/app.key -out certs/app.crt
   ```

   Without `-nodes`, `openssl` asks for a pass phrase and encrypts the key:
   set that phrase in `CATALOG_AZURE_CLIENT_KEY_PASSWORD`. The certificate
   and the key may also be one file. `CATALOG_AZURE_CLIENT_CERTIFICATE` then
   names it and `CATALOG_AZURE_CLIENT_KEY` stays unset:

   ```bash
   cat certs/app.crt certs/app.key > certs/app.pem                                   # one PEM file
   openssl pkcs12 -export -inkey certs/app.key -in certs/app.crt -out certs/app.pfx  # or a .pfx
   ```

   Each of the two files may be PEM or DER. The app joins them in memory and
   writes nothing to disk.
3. As the database's Microsoft Entra administrator, connected to the target
   database, create a user named after the registration and grant it what
   [Confirm database access](#confirm-database-access) lists, starting with
   `CREATE USER [your-app-registration] FROM EXTERNAL PROVIDER`. Grant read
   access only: everyone who uses the container reads through this identity.
4. Copy `.env.container.example` to `.env.container`, which git ignores, and
   fill in the server, the database, the two IDs and one proof:

   ```dotenv
   CATALOG_AZURE_AUTH=service-principal
   CATALOG_AZURE_SERVER=tcp:your-server.database.windows.net,1433
   CATALOG_AZURE_DATABASE=your-database
   CATALOG_AZURE_TENANT_ID=<directory (tenant) ID>
   CATALOG_AZURE_CLIENT_ID=<application (client) ID>

   # one of the two
   CATALOG_AZURE_CLIENT_SECRET='<client secret>'

   CATALOG_AZURE_CLIENT_CERTIFICATE=/certs/app.crt
   CATALOG_AZURE_CLIENT_KEY=/certs/app.key
   ```

   The container sees `certs/` as `/certs`, read-only. The single quotes
   make a value literal, which a secret that holds `$` or `#` needs.
5. With a certificate, let the container read the key. The app runs there as
   user 10001, and a key that only you can read is closed to it. Either hand
   the key to that user, after which only it and root can read the file:

   ```bash
   sudo chown 10001 certs/app.key && sudo chmod 400 certs/app.key
   ```

   The same without `sudo`, through Docker:

   ```bash
   docker run --rm --user 0 -v "$PWD/certs:/certs" ihub-catalog:local \
       sh -c 'chown 10001 /certs/app.key && chmod 400 /certs/app.key'
   ```

   Or keep the key encrypted, readable by all (`chmod 644`) and useless
   without its password, which is in `.env.container`. With rootless Podman
   the first way is `podman unshare chown 10001 certs/app.key`; that one has
   not been tried here.
6. Check the sign-in, then start the workspace:

   ```bash
   docker compose -f deploy/compose.workspace.yaml run --rm app catalog login
   docker compose -f deploy/compose.workspace.yaml run --rm app catalog check-source
   docker compose -f deploy/compose.workspace.yaml up
   ```

   `login` only asks Entra for a token, so it tests step 1 by itself and
   touches no database. `check-source` then connects: it shows the database,
   the registration's name as the database user and, under `sign_in`, the
   mode, the proof and a certificate's thumbprint and expiry date. The
   thumbprint is the one the app registration lists. The server's firewall
   must admit this machine.
   [Run your own workspace in a container](workspace.md#run-your-own-workspace-in-a-container)

The same settings work in a checkout: put them in `.env`, with the paths of
the files on your machine, and run `uv run catalog check-source`.

A certificate is read when the app starts. To replace one, upload the new
certificate to the app registration, put its files in place and restart the
app. From 30 days before the expiry date the app says so each time it
starts. After that date it refuses to sign in, with the date, and the catalog
itself stays available.

The token request leaves from the app, not from the ODBC driver. On a
network that reaches the internet through a proxy, set `HTTPS_PROXY`, and
`REQUESTS_CA_BUNDLE` to the proxy's certificate authority where it inspects
TLS.

#### A managed identity

On an Azure resource that has an identity, two settings and the database's
address are all there is:

```dotenv
CATALOG_AZURE_AUTH=managed-identity
CATALOG_AZURE_SERVER=tcp:your-server.database.windows.net,1433
CATALOG_AZURE_DATABASE=your-database
# Only for a user-assigned identity: its client ID.
# CATALOG_AZURE_CLIENT_ID=<client ID of the identity>
```

Create the database user under the identity's name: the resource's name for
a system-assigned identity, the identity's own name for a user-assigned one.
A secret or a certificate set beside this mode is refused, so a deployment
cannot quietly keep a credential it does not use.

This mode has been checked against a stand-in for Azure's identity endpoint
only. Its first real check is part of deploying to Azure. Anywhere but on an
Azure resource it answers that no managed identity is there, after about
half a minute of asking.

#### The app's own store

`CATALOG_STORE_AZURE_AUTH` takes the same two values, with
`CATALOG_STORE_AZURE_SERVER` and `CATALOG_STORE_AZURE_DATABASE`. The store
is then reached as the same identity as the source, which needs the rights
[Where the app keeps its state](../apps/catalog/README.md#where-the-app-keeps-its-state)
lists on the store's schema as well as read access to the source's. The app
refuses any statement over the source that writes or that names another
schema, and the read-only grant is the second line of defence: with one
identity for both, that line no longer covers the store's schema.

#### Signing in through the connection string

`CATALOG_AZURE_AUTH=dsn` hands `CATALOG_SOURCE_DSN` to Microsoft's ODBC
driver, and with `Authentication=ActiveDirectoryServicePrincipal;UID=<client
ID>;PWD=<client secret>` the driver signs the service principal in. It still
works, and a workspace set up that way keeps running. It writes the secret
into a connection string, and the driver takes a secret only, never a
certificate, so prefer the settings above. There,
`Query exceeded the 5s time budget` at `check-source` usually means that the
server was never reached: check its name in the connection string first,
then whether the database is still waking up.

## Confirm database access

Your identity must exist as a database user, directly or through an Entra group, with SELECT permission on the seven tables. Schema discovery also uses metadata visibility. An administrator can adapt these statements for your user or group in the target database.

```sql
CREATE USER [your-entra-user-or-group] FROM EXTERNAL PROVIDER;
GRANT SELECT ON OBJECT::dbo.PRODUCER_IND TO [your-entra-user-or-group];
GRANT SELECT ON OBJECT::dbo.PRODUCER_KEY TO [your-entra-user-or-group];
GRANT SELECT ON OBJECT::dbo.PRODUCER_LICENSES TO [your-entra-user-or-group];
GRANT SELECT ON OBJECT::dbo.PRODUCER_LOA TO [your-entra-user-or-group];
GRANT SELECT ON OBJECT::dbo.RegEd_LOA_Codes_Licenses TO [your-entra-user-or-group];
GRANT SELECT ON OBJECT::dbo.AGENT_CONTRACTS TO [your-entra-user-or-group];
GRANT SELECT ON OBJECT::dbo.AGENCY_CONTRACTS TO [your-entra-user-or-group];
GRANT VIEW DEFINITION ON SCHEMA::dbo TO [your-entra-user-or-group];
```

Run `CREATE USER` for a principal that still needs to be provisioned. The backend machine also needs network access through your Azure SQL firewall, VPN or private endpoint. Then run the connection check.

```bash
uv run --package catalog-app --extra azure-sql catalog check-source
```

The result shows the connected database, database user and login name. A successful result confirms the network path and authenticated database session. It also shows how large the schema is under `scale` and how far the server has read it under `discovery`. Add `--discover` to time a full read of the schema, which shows whether the defaults suit a large database. Opening Technical catalog in the next step checks table access and discovery.

The blank UI can start and retain local authoring access before the SQL source
is available. Technical catalog shows a persistent error with recovery steps
when sign-in or source access fails. After fixing the connection or renewing
sign-in, use **Retry connection** to reload the tables. An empty table list is
shown only after a successful discovery that found no tables in the schema.

The server reads the schema in the background from startup and saves it in
`source_schema.db` in the data directory (or in the store `CATALOG_STORE`
names), so a restart does not read it again.
A large schema takes a while the first time: about 17 seconds for 10,000 tables
on a local SQL Server, longer on a busy Azure database. Until then Technical
catalog says the schema is still being read and how many tables are done;
retry after a few seconds. Afterwards the saved schema is served at once and
checked for changes in the background at most once a minute, so tables created,
altered or dropped in the database appear within about a minute, and only the
changed tables are read again. If a read times out, the message says so rather
than pointing at sign-in. [Schema discovery and its settings](scale.md#schema-discovery)

Row counts on this page are estimates, shown as `~N`. They come from one query on
`sys.partitions` for the configured schema rather than a `COUNT(*)` per table, so a large
database lists quickly and the login needs no permission beyond reading the tables. The
figure can lag recent loads. **Profile** on a column returns an exact row count for that table.

## Open the empty workspace

Build the frontend if needed, then start the backend.

```bash
npm --prefix apps/catalog/ui ci
npm --prefix apps/catalog/ui run build
uv run --package catalog-app --extra azure-sql catalog serve
```

Open `http://127.0.0.1:8000`. The header should show published v0 and the Domain selector should offer **+ New domain…**. The authoring catalog is empty. Technical catalog discovers the tables already in the configured database and schema.

The persona selector controls the prototype's authoring roles. The Azure SQL connection uses your signed-in Entra identity throughout. Changing from `j.doe` to `r.kim` in the UI changes review permissions within the local catalog.

## Create your domain

1. Select **j.doe — Developer** in the top-right persona selector.
2. In **Knowledge Studio → Create object**, choose **Domain**, or use **Create domain** in the **Technical catalog** notice. You can also use **Domain → + New domain…** in the header.
3. Enter a business-area name, such as `Producer licensing`. The app derives its ID from the name.
4. The app selects the proposed domain and opens a change set if needed. Creating it from the notice keeps you on the same page with your SQL or table selection. Keep that change set active while building the domain.
5. Open **Domain & concepts**, enter its purpose and save with **Save to change set**. You can add example questions as you decide which questions your model should support.

The active change set gives you a draft view of proposed definitions. The header's published option lets you view the last published version. You can build and inspect the draft before accepting its proposals.

## Run your SQL in Knowledge Studio

Open **Knowledge Studio → Add queries**. The blank profile starts with the T-SQL
dialect. The browser retains your SQL, dialect and question across reloads. Saved
sessions retain their registered inputs, findings and review decisions.

1. Paste a trusted SELECT query, including any CTEs or joins it needs.
2. Keep **tsql** selected for Azure SQL syntax such as `TOP`, bracketed identifiers and T-SQL date functions.
3. Enter the business question the query answers in the question input.
4. Click **Preview rows** and inspect the result preview. This works before you create datasets.
5. Confirm the result grain and the values you expect before extracting definitions.

Each run permits one read-only SELECT statement, has a five-second execution budget and returns up to 200 rows to the UI. The preview grid displays the first 50. A truncated preview requires a more selective query or an aggregate when checking counts. Write queries against the configured schema. `GO` batch separators belong in database scripts.

For a connection and data check, you can paste this query yourself.

```sql
SELECT k.PRODUCER_IND_ID, COUNT(*) AS producer_count
FROM dbo.PRODUCER_KEY AS k
GROUP BY k.PRODUCER_IND_ID
ORDER BY k.PRODUCER_IND_ID;
```

The sample baseline returns 1,000 agents for 1001 and 100 agencies for 1002. Both types have digit-only user IDs stored as VARCHAR. The indicator field supplies the type distinction. Your own SELECT queries can replace this example at any point.

## Extract datasets and relationships

Click **Inspect SQL evidence** to inspect findings derived from your SQL. Each finding identifies its SQL evidence and offers specific actions.

1. On the first extraction, physical tables can appear as **is not published yet** findings. Choose **Publish as draft dataset** for a table you want to model. Findings refresh automatically against the resulting change set. After the query's tables are mapped, the extractor can show their filters, value mappings and relationships.
2. Open each new dataset from the left navigation. In **Overview**, give it a business name, a description and a precise answer to **One row is…**. Under **Grain**, add the fields that identify a row to **Identified by**; the check runs against the data as you pick. If key values repeat, it shows the most repeated ones: choose **Count identical rows once** when they are identical copies, otherwise add a field that tells them apart, or choose **New dataset, one row per combination…** when the business counts each combination once. Choose the **Answer columns**.
3. In **Fields**, select each useful field and give it a business name, a description and synonyms. Its values in the data are shown beside it. For a coded field, choose **Create from this field's values** and label the codes. Save your edits; one save covers every tab.
4. Use **Return to SQL evidence** in the same change set. Your query is still open. If you or another editor changed the draft, the findings refresh when you return.
5. Read the evidence and choose the action that represents the business rule. **Not needed** dismisses a finding and **undo** brings it back. **Accept all safe** stages the eligible options together, all of them or none, and refreshes the findings. If the draft changed after the findings were read, nothing is staged and the findings are read again. Table onboarding and options requiring confirmation remain individual decisions. On repeated extractions of this query, matching findings keep their decisions in this draft.

For a table-backed dataset, the catalog answers counts by counting dataset rows with the applicable filters and grouping. The `COUNT(*)` finding reports the dataset population. `COUNT(column)` also reports how many of those rows have a SQL NULL in the column. Choose **Analyze queries** to model a filtered count of a single column. Studio preserves repeated values, excludes SQL NULL and scopes its filters to the metric. The evidence describes the dataset before this query's filters and joins. Verify the effect of joins on row counts. Other aggregates, including sums, averages and distinct counts, stay with the saved SQL.

The **Publish as draft dataset** action creates a local semantic definition. The final **Publish** action happens in Change sets after review.

For the sample's schema, `PRODUCER_KEY` has one row per user ID, while `PRODUCER_LICENSES` has one row per producer and license-line ID. `PRODUCER_LOA` contains association history, including removal dates. Check the full key and intended population before treating multiple association rows as multiple license lines. [Fixture table meanings](../samples/producer_licensing/data_dictionary.csv)

Open a dataset's **Relationships** tab to inspect or create relationships manually. The dialog lets you select the target dataset, all matching field pairs, the cardinality and whether unmatched rows are kept. Run its data check to inspect uniqueness and matches. In Apache Ossie the `from` dataset is the many side. A question can keep the rows that have a match, keep those that have none, or add columns across the relationship. Cardinality decides whether adding columns keeps the result grain. The **Model view** draws the same relationships with crow's-foot ends.

A dataset reads one table or view. For conditions involving several tables together, keep the query as a verified query: **Keep this query → Save as a draft verified query**. When agents should filter its rows freely, publish the SQL as a database view in Azure SQL and add a dataset over the view from **Datasets → + Dataset**.

## Create canonical value mappings

The extractor can infer a value set from a simple CASE expression when its source table is already a draft or published dataset. For example, paste this query, run it and extract it after onboarding `PRODUCER_KEY`.

```sql
SELECT k.PRODUCER_USERID_C, k.PRODUCER_IND_ID,
       CASE k.PRODUCER_IND_ID
           WHEN 1001 THEN 'Agent'
           WHEN 1002 THEN 'Agency'
       END AS producer_type
FROM dbo.PRODUCER_KEY AS k;
```

Inspect the **Value mappings** finding and choose its value-set action. Then open the dataset's **Values** tab to edit business values, source literals and aliases. The **Fields** tab shows which value set is bound to each field and lets you choose an existing set. Save the changes into your active change set.

Use the same flow with your trusted status queries. For this fixture, license status `7011` means Terminated and `7013` means Active. Individual contract status `'93874864'` means Terminated and `'9992143'` means Completed in the baseline encoding. Each field needs the mapping for its own domain. [Every status code of the baseline and how often it occurs](../samples/producer_licensing/baseline/validation.json)

Under **Keep this query**, **Save as a draft verified query** proposes the SQL, dialect and question in the active change set. A draft is not used to answer questions until Knowledge Studio validates it. Use the query picker's **Saved queries** group to reopen a verified query from the active domain, including one staged in the current draft. In a change set, developers and reviewers can already ask its question on **Ask**; the answer is marked "Unapproved draft".

## Discuss a workbench finding

Choose **Ask assistant** on a finding to open the panel on its query, then ask for a read-only explanation. The panel shows the current query under **Working on**. A message sent from **Extract one query** includes the editor's SQL, dialect and question. With a tool-capable model, these are part of the request to the configured provider. Dataset pages use the selected catalog element as context.

To stage a change, send a new message naming the option, for example, “Propose the dataset for the first unmapped table in this query.” The assistant reads the latest draft, rechecks the finding and stages its server-generated proposals with evidence and a confirming role. If a finding has changed, ask it to inspect the query again. Review proposals in the active change set. With the model off, the panel can still explain extraction findings and you can apply their options directly in the workbench.

## Validate, review and publish

1. Open each dataset's **Checks** tab. Inspect missing definitions, identity uniqueness, unmapped values and relationship checks.
2. Click **Review** beside the active change set in the header. Inspect **Business view**, **YAML diff**, **Impact** and **Validation**.
3. Review and accept or reject each proposal. A finding action in Knowledge Studio adds proposals, and the change-set review records their acceptance.
4. Switch the persona to **a.patel — Business owner** when confirming meanings and vocabulary decisions. Switch to **r.kim — Reviewer** for review and publication. The reviewer can also resolve confirmation requirements.
5. Fix validation errors and conflicts, and decide all pending proposals. Inspect any failing verified examples.
6. As reviewer, click **Publish**. The first publication produces version 1, and the header returns to the published model.

Every object offers YAML and JSON views (the dataset editor's **Code** tab, and the panel beside the Model view and list pages), checked against the server as you type. Saving creates proposals. You can also download the catalog from **Domain & concepts → Download catalog (YAML zip)** to inspect or back up the definitions and SQL, or **Download as Apache Ossie** for one strict Ossie document per domain.

## Check natural-language answers after modeling

Open **Ask**, choose the draft or published model, enter a question supported by the definitions you created and press Enter or use the send button. Inspect the result rows, the interpretation, its relationships and the generated SQL. Save a correct answer as a verified example, then review and publish that proposal.

The SQL Run and Extract workflow works with the built-in rules. The optional LLM switch in Ask uses the model configuration documented in the root README. For OpenAI Responses, add the following settings to `.env` and restart the backend.

```dotenv
IHUB_CHAT_MODEL=openai:your-chat-model
OPENAI_API_KEY=your-model-api-key
```

The OpenAI API root defaults to `https://api.openai.com/v1`. A gateway serving
Responses can supply `OPENAI_BASE_URL` with its API root and version prefix.
Historical `LLM_MODEL` plus `LLM_BASE_URL` settings also select Responses.
Every OpenAI generation endpoint must serve `POST /responses`. The Azure SQL
connection uses the configured SQL identity, and model calls use the selected
provider's credentials. [Model configuration and migration](../apps/catalog/README.md#model-selection-and-startup)

The assistant uses Responses function calls and preserves reasoning items
within each request's tool loop. The planner of Ask requests JSON-object output.
The rule planner recognizes a limited set of catalog-based question patterns.
Complex questions can require an LLM or additional modeling. Start with the
datasets, business labels and value sets you have reviewed.
[LLM setup and retrieval](../README.md#optional-llm-configuration)

**Compare variants** lets you paste two or more queries that should answer the same question. In a blank workspace, use **+ Add a query** to add the second variant. Comparisons against the semantic model become more informative after you define the base dataset and identity. Review differences in returned keys and multiplicity before creating counterexample tests.

The fixture supplies 17 SQL reference questions with expected results. You can run each item's `metadata.reference_sql` in Knowledge Studio and choose which questions to model. Their counts apply to the generated baseline. [Fixture evaluations](../samples/producer_licensing/baseline/evaluations.json)

## Resume, reset and diagnose connection errors

Restart with `uv run --package catalog-app --extra azure-sql catalog serve` to resume the local catalog. If Entra requests renewed authentication, run `login` again from the backend machine and retry the query. Stop and restart the backend after switching the Azure CLI account so pooled connections use the selected identity.

**Home → Reset local catalog** asks for confirmation and clears this blank workspace's local authoring history. The command-line equivalent is `uv run --package catalog-app --extra azure-sql catalog serve --reset`. It returns the catalog to version 0. The catalog, run and conversation files are copied beside themselves as `<name>.before-reset-<UTC time>.bak` first; the newest three are kept. With the app's state in PostgreSQL or Azure SQL (`CATALOG_STORE`), the button is refused and the command must name the schema: `catalog serve --reset --reset-store ihub`.

| Symptom | What to check |
| --- | --- |
| `az` executable unavailable | Ensure Azure CLI is installed and its executable directory (containing `az.cmd` on Windows) is on the backend process's PATH. |
| ODBC Driver 17 or 18 not found | Install Microsoft ODBC Driver 18 (or 17) for SQL Server on the backend host. |
| Could not obtain an Azure SQL token through browser MFA | Retry the action and complete the browser sign-in on the backend machine. Check `CATALOG_AZURE_TENANT_ID`, any `CATALOG_AZURE_CLIENT_ID` and your tenant's sign-in policy. |
| Could not obtain an Azure SQL token | Run `login`, complete MFA and confirm tenant and OS account. |
| Device-code login blocked | Use browser login in an environment allowed by your tenant's Conditional Access policy. |
| Browser reports AADSTS900144 with missing client_id | The bare authorization URL printed by Azure CLI lacks the query parameters used by automatic browser sign-in. Cancel that login with Ctrl+C and run `uv run --package catalog-app --extra azure-sql catalog login --device-code`. Open the device sign-in URL printed by this new command and enter its code. Azure CLI supplies its registered client ID. [Azure CLI maintainer explanation](https://github.com/Azure/azure-cli/issues/29364) |
| "CATALOG_AZURE_AUTH=service-principal needs a proof", or "… not both" | A service principal signs in by one proof: set `CATALOG_AZURE_CLIENT_SECRET`, or `CATALOG_AZURE_CLIENT_CERTIFICATE`, and remove the other. |
| "… names a file the app cannot read" | The path is the one inside the container (`/certs/…`), the file is in `certs/`, and user 10001 can read it. See step 5 of [A service principal](#a-service-principal). |
| "The private key does not belong to the certificate" | The key and the certificate were not made together. Name the pair that was, and upload that certificate. |
| "Microsoft Entra refused the service principal's sign-in: …" | The sentence names the setting. For "the certificate is not one the app registration lists", upload the `.crt` and compare the thumbprint there with the one in the message or in `check-source`. |
| "Could not reach Microsoft Entra" | The machine has no way to `login.microsoftonline.com`. Check the network, `HTTPS_PROXY` and `REQUESTS_CA_BUNDLE`. |
| "No managed identity answered here" | `managed-identity` works on an Azure resource with an identity assigned. Elsewhere choose `service-principal`. |
| Login failed for token-identified principal | Confirm the Entra identity or group is provisioned in this specific database with the required permissions. |
| Connection timeout or server unavailable | Confirm hostname, port, firewall, VPN and private DNS resolution. |
| "The source schema is still being read (N of M tables read)" (HTTP 503) | The first read of a large schema runs in the background after startup and resumes after a restart. Technical catalog shows its progress and lists the tables read so far. Search covers catalog definitions meanwhile. `GET /api/status` reports `discovery`. |
| "Listing the source schema took longer than …" or "Reading N table(s) took longer than …" (HTTP 504) | The database answered too slowly, which is not a sign-in problem. Run `catalog check-source --discover` to time a full read, then raise `CATALOG_DISCOVERY_STATEMENT_TIMEOUT_S` or lower `CATALOG_DISCOVERY_BATCH`. A table that alone runs past the limit is skipped until the next refresh. |
| Technical catalog warns that the schema read stopped early | The read reached `CATALOG_DISCOVERY_BUDGET_S` (`partial`). It resumes at the next refresh, or now with **Refresh**. |
| "N checks did not fit in the time allowed" or `pending_checks` on publish | Checks run within `CATALOG_CHECK_BUDGET_S`. Run checks again to continue from the kept results, raise the budget, or publish with a waiver. |
| SELECT or metadata permission denied | Check grants for your database user or Entra group on the configured schema and tables. |
| Query references a different schema | Use `CATALOG_SOURCE_SCHEMA` and fully qualified names for that schema. |
| Old tables, domains or changes appear | Check `CATALOG_PROFILE`, exported environment overrides, `CATALOG_DATA_DIR` and the selected change set. |
| Empty preview | Check literal codes, join predicates and filters against Technical catalog samples. |

For an existing full ODBC connection string, use `CATALOG_AZURE_AUTH=dsn` and set `CATALOG_SOURCE_DSN`.

To open a local sample while `.env` selects Azure SQL, set both profile and source explicitly for that process.

```bash
CATALOG_PROFILE=clinvar CATALOG_SOURCE=sqlite uv run catalog serve
CATALOG_PROFILE=licensing CATALOG_SOURCE=sqlite uv run catalog serve
```

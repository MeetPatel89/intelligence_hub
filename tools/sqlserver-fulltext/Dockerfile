# SQL Server 2022 with Full-Text Search, for running the store and word index checks on SQL Server.
# The official image leaves the feature out, and word search on SQL Server needs it (Azure SQL has it).
#
#   docker build -t ihub-mssql-fts:2022 tools/sqlserver-fulltext
#   docker run -d --name store-mssql -e ACCEPT_EULA=Y -e MSSQL_SA_PASSWORD=... -p 127.0.0.1:51433:1433 ihub-mssql-fts:2022
FROM mcr.microsoft.com/mssql/server:2022-latest
USER root
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends curl gnupg ca-certificates; \
    if ! ls /etc/apt/sources.list.d/ | grep -qi mssql; then \
      curl -fsSL https://packages.microsoft.com/keys/microsoft.asc | gpg --dearmor -o /usr/share/keyrings/microsoft-prod.gpg; \
      . /etc/os-release; \
      curl -fsSL https://packages.microsoft.com/config/ubuntu/${VERSION_ID}/mssql-server-2022.list -o /etc/apt/sources.list.d/mssql-server-2022.list; \
      apt-get update; \
    fi; \
    apt-get install -y mssql-server-fts; \
    apt-get clean; rm -rf /var/lib/apt/lists/*
USER mssql

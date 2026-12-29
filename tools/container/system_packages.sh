#!/bin/sh
# Install the system packages the image needs on top of its Python base. The Dockerfile runs this once, as
# root, in the stage that becomes the image.
#
#   MICROSOFT_PACKAGES   nothing, or the address of a proxy: Microsoft ODBC Driver 18 for SQL Server, from
#                        Microsoft's package repository or from that proxy of it
#                        index: the driver came with the Python packages (odbc_driver.py registers it), so
#                        only the libraries it is loaded with are installed, and only where the base has none
#                        none: no driver, and nothing is installed
#   DEBIAN_MIRROR        a mirror of Debian's packages, in place of the address the base image names
#   /run/secrets/apt     a file of package sources of this machine's own, read in place of every other one
#   /run/secrets/ca      a PEM bundle of the authorities to trust
#
# A package the base image holds already stays the one it holds. The image keeps no source, list or
# authority of this step: it has the package sources its base came with.
set -eu
PATH="${PATH}:/usr/sbin:/sbin"

microsoft="${MICROSOFT_PACKAGES:-}"
mirror="${DEBIAN_MIRROR:-}"

if [ -s /run/secrets/apt ]; then
    if [ -n "${mirror}" ] || { [ -n "${microsoft}" ] && [ "${microsoft}" != index ] && [ "${microsoft}" != none ]; }; then
        echo "The secret apt says where every package is fetched from. Give it without DEBIAN_MIRROR and" \
             "without an address in MICROSOFT_PACKAGES." >&2
        exit 1
    fi
fi

case "${microsoft}" in
    none)
        echo "No ODBC driver is installed (MICROSOFT_PACKAGES=none)."
        exit 0 ;;
    index)
        # pyodbc loads the driver manager, the driver is linked with Kerberos' library, and it loads libcurl
        # when it fetches a Microsoft Entra token itself.
        wanted=""
        for needed in libodbc.so.2=libodbc2 libgssapi_krb5.so.2=libgssapi-krb5-2 libcurl.so.4=libcurl4; do
            ldconfig -p | grep -q "[[:space:]]${needed%%=*} " || wanted="${wanted} ${needed##*=}"
        done
        if [ -z "${wanted}" ]; then
            echo "The base image holds every library the ODBC driver is loaded with: nothing is installed."
            exit 0
        fi ;;
    *)
        # libcurl is not among the packages the driver names: without it, a service principal's sign-in
        # waits until it times out and never says why.
        wanted="msodbcsql18 libgssapi-krb5-2 libcurl4" ;;
esac

options=""
if [ -s /run/secrets/apt ]; then
    # This machine's own sources, and no other, for this step. apt reads a file by its name: one written as
    # "Types:" paragraphs has to end in .sources.
    if grep -q '^Types:' /run/secrets/apt; then own=/tmp/build-apt.sources; else own=/tmp/build-apt.list; fi
    install -m 0644 /run/secrets/apt "${own}"
    options="-o Dir::Etc::sourcelist=${own} -o Dir::Etc::sourceparts=-"
else
    if [ -n "${mirror}" ]; then
        if [ ! -f /etc/apt/sources.list.d/debian.sources ]; then
            echo "DEBIAN_MIRROR stands in for the address in /etc/apt/sources.list.d/debian.sources, which this" \
                 "base image does not have. Give its package sources as the secret apt=FILE instead." >&2
            exit 1
        fi
        # A mirror takes the place of the address before the first path, and keeps the path.
        cp /etc/apt/sources.list.d/debian.sources /tmp/debian.sources
        sed -i -E "s|^(URIs:) [a-z]+://[^/]+|\1 ${mirror%/}|" /etc/apt/sources.list.d/debian.sources
    fi
    if [ "${microsoft}" != index ]; then
        # Microsoft's repository is written down for one Debian release, which has to be this base image's.
        . /etc/os-release
        if ! grep -qx "Suites: ${VERSION_CODENAME}" /tmp/microsoft-prod.sources; then
            echo "tools/container/microsoft-prod.sources is not for Debian ${VERSION_CODENAME}" >&2
            exit 1
        fi
        cp /tmp/microsoft-prod.sources /etc/apt/sources.list.d/microsoft-prod.sources
        if [ -n "${microsoft}" ]; then
            sed -i -E "s|^(URIs:) [a-z]+://[^/]+|\1 ${microsoft%/}|" /etc/apt/sources.list.d/microsoft-prod.sources
        fi
    fi
fi
if [ -s /run/secrets/ca ]; then
    # apt fetches as its own user, which cannot read a secret: it is given a copy for this step.
    install -m 0644 /run/secrets/ca /tmp/build-ca.pem
    options="${options} -o Acquire::https::CAInfo=/tmp/build-ca.pem"
fi

# A source that does not answer stops the step there, with its own reason, and not as a package nobody has.
# Installing the driver accepts Microsoft's licence terms for it.
apt-get ${options} -o APT::Update::Error-Mode=any update
ACCEPT_EULA=Y apt-get ${options} install -y --no-install-recommends --no-upgrade ${wanted}

if [ -f /tmp/debian.sources ]; then mv /tmp/debian.sources /etc/apt/sources.list.d/debian.sources; fi
rm -rf /tmp/build-ca.pem /tmp/build-apt.sources /tmp/build-apt.list \
       /etc/apt/sources.list.d/microsoft-prod.sources /var/lib/apt/lists/*

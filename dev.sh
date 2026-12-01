#!/usr/bin/env bash
set -euo pipefail

# Local package index for rf-py-sdk until it is published (PEP 503 "simple" layout):
#   ./dev.sh --update-local-pypi   build the SDK wheel into local/pypi
#   ./dev.sh --start-local-pypi    serve it at http://127.0.0.1:8025/ (what `rfpy addon add reproflow` locks against)
# The wheel is built with a fixed SOURCE_DATE_EPOCH, so rebuilding the same code gives
# the same sha256 and the projects' uv.lock stays valid.

PORT="${RF_LOCAL_PYPI_PORT:-8025}"

update_local_pypi() {
    rm -rf ./rf-py/sdk/dist
    SOURCE_DATE_EPOCH=315532800 uv build --wheel ./rf-py/sdk
    mkdir -p ./local/pypi/rf-py-sdk
    cp ./rf-py/sdk/dist/*.whl ./local/pypi/rf-py-sdk/
    {
        echo '<!DOCTYPE html>'
        echo '<html>'
        echo '  <body>'
        for wheel in ./local/pypi/rf-py-sdk/*.whl; do
            name=$(basename "$wheel")
            echo "    <a href=\"${name}#sha256=$(sha256sum "$wheel" | head -c 64)\">${name}</a>"
        done
        echo '  </body>'
        echo '</html>'
    } > ./local/pypi/rf-py-sdk/index.html
    cat > ./local/pypi/index.html << EOF
<!DOCTYPE html>
<html>
  <body>
    <a href="rf-py-sdk/">rf-py-sdk</a>
  </body>
</html>
EOF
}

case "${1-}" in
  --update-local-pypi)
    update_local_pypi
    ;;
  --start-local-pypi)
    cd ./local/pypi && python3 -m http.server "$PORT" --bind 127.0.0.1
    ;;
  *)
    echo "usage: $0 --update-local-pypi | --start-local-pypi" >&2
    exit 2
    ;;
esac

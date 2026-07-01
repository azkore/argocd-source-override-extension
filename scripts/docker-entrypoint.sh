#!/bin/sh
set -eu

mkdir -p /tmp/extensions/source-override
cp /opt/source-override/extension.js /tmp/extensions/source-override/extension-source-override.js

exec source-override-extension server

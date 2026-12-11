#!/bin/sh
# builds the test and runs it. Usage: tests/e2e/run.sh [--limit N] [--concurrency N] [--llm-sample N] [--cases FILE]

# stop at the first failing command (for example a build error)
set -e
# work from the repo root, so every path below and in run.ts is relative to it
cd "$(dirname "$0")/../.."
# bundles run.ts with the extension's esbuild: Clerk is swapped for clerk.ts, and react points at the extension's copy
# so the components and useApi share one React
# the built file goes in the temp folder, not the repo
bundle="${TMPDIR:-/tmp}/tokenwatching-e2e.mjs"
# --bundle pulls run.ts and every extension file it imports into one file, with types stripped (no type checking).
# --alias swaps packages: Clerk for the stub, react for the extension's copy (the repo has two, and mixing them breaks hooks).
# --define fills in import.meta.env.VITE_API_URL, which Vite normally provides, with the test backend's address.
# --banner gives the ESM bundle a require(), which react-dom/server needs for Node's built-in modules
extension/node_modules/.bin/esbuild tests/e2e/run.ts --bundle --platform=node --format=esm --log-level=warning \
  --outfile="$bundle" \
  --alias:@clerk/chrome-extension=./tests/e2e/clerk.ts \
  --alias:react=./extension/node_modules/react --alias:react-dom=./extension/node_modules/react-dom \
  --define:import.meta.env.VITE_API_URL='"http://127.0.0.1:8765"' \
  --banner:js="import { createRequire } from 'node:module'; const require = createRequire(import.meta.url);"
# runs the bundle, passing the flags through
exec node "$bundle" "$@"

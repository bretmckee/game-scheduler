#!/bin/bash
# Copyright 2026 Bret McKee
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.



cd "$(dirname "$0")/.."

# Match CI: pyproject.toml's testpaths and addopts select every non-integration,
# non-e2e test under tests/, including tests/shared.
PYTEST_ARGS=(
    --timeout=30
    -qq
)

if [[ "${1:-}" == "--coverage" ]]; then
    PYTEST_ARGS+=(-p no:randomly --cov --cov-report=xml '--cov-report=')
fi

output=$(uv run pytest "${PYTEST_ARGS[@]}" 2>&1)
rc=$?

if [[ $rc -ne 0 ]]; then
    echo "$output"
    exit $rc
fi

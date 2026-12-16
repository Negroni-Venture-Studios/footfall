# Third-party licences

Footfall is MIT licensed and [LICENSE](LICENSE) has the text. It includes, adapts, or installs the third-party software and assets below. Every licence is compatible with distributing Footfall as MIT. `scripts/check_licences.py` checks every installed Python package in CI.

The full licence texts ship with every package in its `*.dist-info/licenses` folder.

## Python packages Footfall runs on

These packages use the Apache-2.0, BSD-3-Clause, LGPL-3.0-or-later, MIT, MIT-0, MPL-2.0, and PSF-2.0 licences. Five are permissive. MPL-2.0 applies only to its own files, and the LGPL lets an MIT project install jwcrypto unchanged, so all seven are compatible with distributing Footfall under MIT. For each pull request CI runs `scripts/check_licences.py` over every installed package including the development tools. It fails on any licence it does not know to be compatible.

| Package | Licence | Used for |
|---|---|---|
| anthropic | Apache-2.0 | The Anthropic API client, which drives the testers |
| playwright | Apache-2.0 | Driving the browsers |
| greenlet | MIT and PSF-2.0 | Playwright's synchronous calls |
| anyio | MIT | The Anthropic client's async support |
| sniffio | Apache-2.0 or MIT | Telling the Anthropic client which async library runs it |
| typing-extensions | PSF-2.0 | Newer typing features for the Anthropic client and pydantic |
| httpx2 | BSD-3-Clause | The Anthropic client's HTTP requests |
| httpcore2 | BSD-3-Clause | The connections under httpx2 |
| h11 | MIT | HTTP/1.1 for httpcore2 and Uvicorn |
| idna | BSD-3-Clause | Internationalised host names for httpx2 |
| truststore | MIT | The system's certificate store, for httpx2's TLS |
| pydantic | MIT | The Anthropic client's data models |
| pydantic-core | MIT | pydantic's validation |
| annotated-types | MIT | Constraints in pydantic's types |
| typing-inspection | MIT | pydantic's reading of type annotations |
| docstring-parser | MIT | The Anthropic client's tool definitions |
| jiter | MIT | The Anthropic client's JSON parsing |
| opentelemetry-api | Apache-2.0 | The Anthropic client's tracing hooks |
| django | BSD-3-Clause | The database of runs: its models and migrations |
| asgiref | BSD-3-Clause | Django's bridge between synchronous and asynchronous code |
| sqlparse | BSD-3-Clause | Django's reading of SQL |
| uvicorn | BSD-3-Clause | Serving the web process |
| click | BSD-3-Clause | Uvicorn's command line, which Footfall's own does not use |
| cryptography | Apache-2.0 or BSD-3-Clause | Signing the GitHub App's tokens |
| cffi | MIT-0 | cryptography's link to its compiled code |
| pycparser | BSD-3-Clause | cffi's reading of C declarations |
| django-oauth-toolkit | BSD-3-Clause | The OAuth server for the MCP endpoint |
| oauthlib | BSD-3-Clause | The OAuth protocol under django-oauth-toolkit |
| jwcrypto | LGPL-3.0-or-later | django-oauth-toolkit's signed tokens, which Footfall does not use |
| requests | Apache-2.0 | django-oauth-toolkit's fetches, which Footfall does not use |
| urllib3 | MIT | The connections under requests |
| certifi | MPL-2.0 | The certificate list for requests |
| charset-normalizer | MIT | requests' reading of response text |

## Fonts and icons

| Asset | Licence | Where |
|---|---|---|
| Geist and Geist Mono, by Vercel | SIL Open Font Licence 1.1 | `docs/diagrams/fonts/` and `footfall/web/static/fonts/`, each with `OFL.txt` |
| Phosphor icons, from `@phosphor-icons/core` v2.0.8 | MIT | `footfall/web/static/icons/`, with `LICENSE.txt` |
| The GitHub mark, linking to the source in the footer | GitHub's logo guidelines, which allow it for linking to a project on GitHub (https://github.com/logos) | `footfall/web/static/icons/github-mark.svg` |

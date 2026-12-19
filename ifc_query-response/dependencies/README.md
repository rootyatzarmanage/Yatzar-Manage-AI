# IFC Desk dependencies and sizes

Plan for approximately **7.10 GB of downloads** on a fresh Windows x64 setup with Docker Desktop already installed. Existing models, image layers and package caches can reduce that amount. The launcher handles installation.

[Open the dependency inventory in CSV format](sizes.csv) for individual versions and byte counts. This is a reference report. The installer reads the verified CastorIQ lockfile, desk.py, compose.yaml and the Windows launcher.

| Component | Version or tag | Download | Installed files |
| --- | --- | ---: | ---: |
| Ollama container | ollama/ollama:latest | 3.48 GB | Unmeasured |
| Qwen3 | qwen3:4b-instruct | 2.50 GB | 2.50 GB |
| Embedding model | mxbai-embed-large:latest | 669.62 MB | 669.62 MB |
| PostgreSQL and pgvector | pgvector/pgvector:pg16 | 170.78 MB | Unmeasured |
| Python packages | 127 packages | 124.76 MB | 384.08 MB |
| CastorIQ | 2a65f153576a | 121.43 MB | 16.68 MB |
| Python | 3.12.16 | 22.44 MB | 64.46 MB |
| uv | 0.13.16 | 16.22 MB | 33.89 MB |
| Docker Desktop | User prerequisite | Unmeasured | Unmeasured |

**Measured installed files total 3.67 GB before Docker images and other storage.** This is a subtotal. Allow additional space for Docker Desktop, unpacked containers, downloaded archives, caches, the PostgreSQL volume, temporary extraction and uploaded IFC files. Logical file sizes can differ from space allocated on disk.

## Measurement details

- All units are decimal. One GB equals 1,000,000,000 bytes. Blank CSV fields are unknown, not zero.
- The Python list comes from the clean Windows CPython 3.12 install. Download estimates use compatible wheels listed in the pinned uv.lock, the py-ubjson source archive and the [DuckDB wheel from PyPI](https://pypi.org/pypi/duckdb/1.4.4/json). Package sizes count installed files listed in each distribution, excluding bytecode. The summary measures the entire virtual environment including its small amount of shared overhead.
- The [CastorIQ archive](https://github.com/CarloCogni/CastorIQ/tree/2a65f153576a895bb58f2abcadfd747ae0deba32) is larger than the installed subset. The launcher skips unneeded frontend and static assets. The Python download is approximate, based on the 21.4 MiB reported by uv.
- Model sizes use locally verified manifest blobs, with shared blobs counted once. Docker transfer estimates use the Linux amd64 manifests for [Ollama](https://hub.docker.com/v2/repositories/ollama/ollama/tags/latest) and [pgvector](https://hub.docker.com/v2/repositories/pgvector/pgvector/tags/pg16). These tags and model tags can change. The estimate excludes the repository clone, build tools, network overhead and optional updates.
- For actual Docker usage after setup, run `docker system df -v`. The CSV lists each Python package once and omits the aggregate Python row to prevent double counting.

## Python packages

| Package | Version | Required by | Download | Installed |
| --- | --- | --- | ---: | ---: |
| ifcopenshell | 0.8.4.post1 | CastorIQ direct | 24.42 MB | 81.39 MB |
| pymupdf | 1.27.2.2 | CastorIQ direct | 19.24 MB | 48.40 MB |
| numpy | 2.4.2 | Transitive | 12.31 MB | 40.99 MB |
| duckdb | 1.4.4 | IFC Desk | 12.27 MB | 35.95 MB |
| django | 5.2.11 | CastorIQ direct | 8.29 MB | 23.39 MB |
| pillow | 12.1.1 | CastorIQ direct | 7.03 MB | 14.61 MB |
| lxml | 6.0.2 | Transitive | 4.01 MB | 9.06 MB |
| psycopg-binary | 3.3.2 | Transitive | 3.54 MB | 14.02 MB |
| cryptography | 46.0.5 | CastorIQ direct | 3.48 MB | 9.58 MB |
| twisted | 25.5.0 | Transitive | 3.20 MB | 13.31 MB |
| langchain-community | 0.4.1 | CastorIQ direct | 2.53 MB | 9.18 MB |
| autobahn | 25.12.2 | Transitive | 2.16 MB | 6.71 MB |
| sqlalchemy | 2.0.46 | Transitive | 2.14 MB | 8.81 MB |
| pydantic-core | 2.41.5 | Transitive | 2.02 MB | 5.66 MB |
| faker | 40.11.0 | Transitive | 1.99 MB | 8.89 MB |
| shapely | 2.1.2 | Transitive | 1.72 MB | 5.10 MB |
| pygments | 2.19.2 | Transitive | 1.23 MB | 4.54 MB |
| djangorestframework | 3.16.1 | CastorIQ direct | 1.08 MB | 3.22 MB |
| langchain-classic | 1.0.1 | Transitive | 1.04 MB | 2.52 MB |
| anthropic | 0.99.0 | CastorIQ direct | 700.6 kB | 2.32 MB |
| langchain-core | 1.3.3 | Transitive | 543.9 kB | 2.34 MB |
| zstandard | 0.25.0 | Transitive | 506.3 kB | 1.38 MB |
| sentry-sdk | 2.59.0 | CastorIQ direct | 468.4 kB | 1.71 MB |
| pydantic | 2.12.5 | CastorIQ direct | 463.6 kB | 1.85 MB |
| aiohttp | 3.13.3 | Transitive | 455.4 kB | 1.46 MB |
| pytest | 9.0.2 | CastorIQ direct | 374.8 kB | 1.43 MB |
| tzdata | 2025.3 | Transitive | 348.5 kB | 584.6 kB |
| pypdf | 6.6.2 | CastorIQ direct | 329.1 kB | 1.42 MB |
| langsmith | 0.6.8 | Transitive | 319.2 kB | 1.40 MB |
| python-docx | 1.2.0 | CastorIQ direct | 253.0 kB | 1.55 MB |
| openpyxl | 3.1.5 | CastorIQ direct | 250.9 kB | 864.0 kB |
| python-dateutil | 2.9.0.post0 | Transitive | 229.9 kB | 441.8 kB |
| greenlet | 3.3.1 | Transitive | 227.2 kB | 632.1 kB |
| psycopg | 3.3.2 | CastorIQ direct | 212.8 kB | 731.9 kB |
| zope-interface | 8.2 | Transitive | 212.4 kB | 979.8 kB |
| gitpython | 3.1.46 | CastorIQ direct | 208.6 kB | 692.5 kB |
| jiter | 0.14.0 | Transitive | 201.6 kB | 542.8 kB |
| cffi | 2.0.0 | Transitive | 183.6 kB | 563.6 kB |
| uuid-utils | 0.14.0 | Transitive | 182.6 kB | 408.9 kB |
| pyasn1-modules | 0.4.2 | Transitive | 181.3 kB | 735.0 kB |
| langgraph | 1.0.7 | CastorIQ direct | 157.4 kB | 656.0 kB |
| pyyaml | 6.0.3 | Transitive | 154.0 kB | 478.4 kB |
| certifi | 2026.1.4 | Transitive | 152.9 kB | 279.2 kB |
| groq | 0.37.1 | CastorIQ direct | 137.5 kB | 523.3 kB |
| urllib3 | 2.6.3 | Transitive | 131.6 kB | 433.6 kB |
| orjson | 3.11.7 | Transitive | 125.0 kB | 303.8 kB |
| ormsgpack | 1.12.2 | Transitive | 117.5 kB | 228.6 kB |
| anyio | 4.12.1 | Transitive | 113.6 kB | 457.6 kB |
| lark | 1.3.1 | Transitive | 113.2 kB | 358.2 kB |
| langchain | 1.2.8 | CastorIQ direct | 109.0 kB | 445.2 kB |
| markdown | 3.10.2 | CastorIQ direct | 108.2 kB | 380.5 kB |
| charset-normalizer | 3.4.4 | Transitive | 107.1 kB | 371.3 kB |
| yarl | 1.22.0 | Transitive | 87.2 kB | 269.4 kB |
| pyasn1 | 0.6.2 | Transitive | 83.4 kB | 382.0 kB |
| httpcore | 1.0.9 | Transitive | 78.8 kB | 288.2 kB |
| hyperlink | 21.0.0 | Transitive | 74.6 kB | 206.8 kB |
| packaging | 26.0 | Transitive | 74.4 kB | 277.1 kB |
| django-axes | 8.3.1 | CastorIQ direct | 74.2 kB | 200.2 kB |
| httpx | 0.28.1 | CastorIQ direct | 73.5 kB | 342.7 kB |
| msgpack | 1.1.2 | Transitive | 72.7 kB | 184.7 kB |
| idna | 3.11 | Transitive | 71.0 kB | 354.2 kB |
| cbor2 | 5.8.0 | Transitive | 69.8 kB | 246.8 kB |
| attrs | 25.4.0 | Transitive | 67.6 kB | 233.5 kB |
| langgraph-sdk | 0.3.3 | Transitive | 67.0 kB | 369.7 kB |
| requests | 2.32.5 | Transitive | 64.7 kB | 204.5 kB |
| gitdb | 4.0.12 | Transitive | 62.8 kB | 181.2 kB |
| pyopenssl | 25.3.0 | Transitive | 57.3 kB | 233.0 kB |
| requests-toolbelt | 1.0.0 | Transitive | 54.5 kB | 146.1 kB |
| pydantic-settings | 2.12.0 | Transitive | 51.9 kB | 191.5 kB |
| marshmallow | 3.26.2 | Transitive | 51.0 kB | 198.0 kB |
| langchain-anthropic | 1.4.3 | CastorIQ direct | 50.4 kB | 215.1 kB |
| py-ubjson | 0.16.1 | Transitive | 50.3 kB | 54.6 kB |
| pycparser | 3.0 | Transitive | 48.2 kB | 203.9 kB |
| langgraph-checkpoint | 4.0.0 | Transitive | 46.3 kB | 177.6 kB |
| sqlparse | 0.5.5 | Transitive | 46.1 kB | 194.6 kB |
| multidict | 6.7.1 | Transitive | 46.1 kB | 132.2 kB |
| typing-extensions | 4.15.0 | Transitive | 44.6 kB | 178.3 kB |
| frozenlist | 1.8.0 | Transitive | 44.6 kB | 110.4 kB |
| ujson | 5.11.0 | Transitive | 43.9 kB | 90.4 kB |
| automat | 25.4.16 | Transitive | 42.8 kB | 204.6 kB |
| propcache | 0.4.1 | Transitive | 41.7 kB | 100.4 kB |
| h11 | 0.16.0 | Transitive | 37.5 kB | 104.1 kB |
| factory-boy | 3.3.3 | CastorIQ direct | 37.0 kB | 121.3 kB |
| langgraph-prebuilt | 1.0.7 | Transitive | 35.3 kB | 131.8 kB |
| langchain-text-splitters | 1.1.0 | CastorIQ direct | 34.2 kB | 123.1 kB |
| xxhash | 3.6.0 | Transitive | 31.5 kB | 79.2 kB |
| django-crispy-forms | 2.6 | CastorIQ direct | 31.5 kB | 128.7 kB |
| channels | 4.3.2 | CastorIQ direct | 31.3 kB | 86.8 kB |
| txaio | 25.12.2 | Transitive | 31.2 kB | 76.3 kB |
| langchain-ollama | 1.0.1 | CastorIQ direct | 29.2 kB | 106.0 kB |
| daphne | 4.2.1 | Transitive | 29.0 kB | 133.3 kB |
| dataclasses-json | 0.6.7 | Transitive | 28.7 kB | 92.9 kB |
| tenacity | 9.1.2 | Transitive | 28.2 kB | 83.5 kB |
| pgvector | 0.4.2 | CastorIQ direct | 27.4 kB | 68.7 kB |
| colorama | 0.4.6 | Transitive | 25.3 kB | 77.8 kB |
| pytest-django | 4.11.1 | CastorIQ direct | 25.3 kB | 77.5 kB |
| crispy-bootstrap5 | 2026.3 | CastorIQ direct | 24.8 kB | 41.0 kB |
| asgiref | 3.11.1 | Transitive | 24.3 kB | 74.6 kB |
| smmap | 5.0.2 | Transitive | 24.3 kB | 69.3 kB |
| docstring-parser | 0.18.0 | Transitive | 22.5 kB | 73.6 kB |
| isodate | 0.7.2 | Transitive | 22.3 kB | 63.3 kB |
| python-dotenv | 1.2.1 | CastorIQ direct | 21.2 kB | 105.8 kB |
| incremental | 24.11.0 | Transitive | 21.1 kB | 144.1 kB |
| pluggy | 1.6.0 | Transitive | 20.5 kB | 66.0 kB |
| whitenoise | 6.12.0 | CastorIQ direct | 20.3 kB | 54.8 kB |
| distro | 1.9.0 | Transitive | 20.3 kB | 116.9 kB |
| langchain-groq | 1.1.2 | CastorIQ direct | 19.4 kB | 77.3 kB |
| et-xmlfile | 2.0.0 | Transitive | 18.1 kB | 59.4 kB |
| django-solo | 2.5.1 | CastorIQ direct | 16.9 kB | 35.4 kB |
| aiohappyeyeballs | 2.6.1 | Transitive | 15.3 kB | 41.4 kB |
| typing-inspection | 0.4.2 | Transitive | 14.6 kB | 53.8 kB |
| ollama | 0.6.1 | CastorIQ direct | 14.4 kB | 65.6 kB |
| annotated-types | 0.7.0 | Transitive | 13.6 kB | 37.2 kB |
| constantly | 23.10.4 | Transitive | 13.5 kB | 58.5 kB |
| jsonpatch | 1.33 | Transitive | 12.9 kB | 40.6 kB |
| django-ratelimit | 4.1.0 | CastorIQ direct | 11.6 kB | 38.5 kB |
| service-identity | 24.2.0 | Transitive | 11.4 kB | 31.3 kB |
| six | 1.17.0 | Transitive | 11.1 kB | 38.1 kB |
| sniffio | 1.3.1 | Transitive | 10.2 kB | 23.1 kB |
| httpx-sse | 0.4.3 | Transitive | 9.0 kB | 20.4 kB |
| typing-inspect | 0.9.0 | Transitive | 8.8 kB | 31.6 kB |
| jsonpointer | 3.0.0 | Transitive | 7.6 kB | 17.2 kB |
| aiosignal | 1.4.0 | Transitive | 7.5 kB | 17.4 kB |
| iniconfig | 2.3.0 | Transitive | 7.5 kB | 18.5 kB |
| langchain-protocol | 0.0.15 | Transitive | 7.0 kB | 21.8 kB |
| mypy-extensions | 1.1.0 | Transitive | 5.0 kB | 10.7 kB |
| docx2txt | 0.9 | CastorIQ direct | 4.0 kB | 6.4 kB |

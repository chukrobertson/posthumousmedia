# Local operations

Use a supported Linux host with Python 3.12+, Ollama, GPU telemetry (`nvidia-smi`
for the validated NVIDIA path), cgroup v2 and an available systemd user manager.
Install model files through your own Ollama installation; none are redistributed.

Run `./quick-start.sh` once for dependencies, database migrations and starting
roster. Thereafter `./open-studio.sh` reuses the web service and opens the Agora.
Run `python3 ops/install_desktop.py` explicitly if you want Linux desktop/menu
shortcuts. The web launcher does not grant autonomous inference or restart a
shared Ollama instance.

Configuration comes from environment variables and the local database. `.env`
is not automatically loaded; `.env.example` documents supported examples. The
Django secret is supplied in the environment or generated into ignored
`ops/runtime/django-secret-key` with owner-only file permissions. The default web
host is loopback. Do not expose the Studio itself as the GitHub Pages backend.

## Main-turn GPU / CPU aftercare

Main turns request the configured Gemma model on the existing GPU endpoint.
The dedicated CPU service is an explicit host deployment, not something a fresh
clone silently installs. Its pinned manifest must match the deployment code, and
private model files are staged using independent reflinks on the same filesystem.
Shared model manifests and applications are not modified.

For a fresh host, inspect `ops/install_cpu_aftercare.py` and confirm the pinned
model, installed binary, cgroup delegation and available memory first. Then run
it explicitly with your paths, for example:

```sh
POSTHUMOUS_OLLAMA_MODELS=/path/to/shared/ollama/models \
POSTHUMOUS_CPU_ROOT=/path/on/the/same/filesystem/studio-cpu \
.venv/bin/python ops/install_cpu_aftercare.py
```

It requires reflink-capable storage, compatible user memory/swap controls and
sufficient system headroom. Installation alone does not run persona inference
or authorize autonomy. The private binding and reviewed unit copy live under
`ops/runtime/`; do not commit them. Once installed, an unavailable/malformed
binding defers aftercare rather than silently rerouting it. An explicit
`POSTHUMOUS_CPU_AFTERCARE=0` override is available for isolated tests/rollback.
CPU aftercare may be slow and can defer under unchanged request limits.

## Run or pause the Agora

Use **Start Agora** in the app with a listed duration. Existing request/allowance
ceilings and hardware admission still apply. The optional Studio-activity choice
shares the allowance and ambient opportunities. Silence and deferral are valid.
A cutoff pauses autonomous processing automatically; closing the browser does
not stop the window. Use **Pause Agora now** to end early.

The Governor page shows admission reasons and measured conditions. Residency,
active inference and competing workloads are distinct. Do not unload shared
models or kill unrelated work to pass an admission test. Cancellation retains
partial records and requires the appropriate verified CPU completion or GPU
quiescence before further inference. An explicit private quiet interval delays
that persona's autonomous work, including aftercare.

For terminal operation, `manage.py agora_session --help` and
`manage.py studio_worker --help` document the existing commands. Running a worker
alone does not authorize independent computation. Public publishing has separate
controls; see [Publication](PUBLICATION.md).

## Preservation and tests

Use `manage.py backup_studio --destination /path/to/new/backup` for an online
SQLite backup, integrity check, source/content archive and checksum manifest.
Treat backups, source corpus, database, private content, previous experiments and
runtime bindings as local records. Git is not the intellectual-history backup.

Run tests in a separate checkout while a production worker is active: host locks
are keyed to the project path. CI uses an isolated database and scripted model
responses; it needs no GPU, model download or live inference. No recurring
schedule is authorized by installing or opening the app.

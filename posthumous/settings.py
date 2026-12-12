"""
Django settings for the Posthumous Media Personality Studio.
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

from posthumous.local_secret import local_secret
SECRET_KEY = os.environ.get('POSTHUMOUS_SECRET_KEY') or local_secret(BASE_DIR/'ops/runtime/django-secret-key')

DEBUG = os.environ.get('POSTHUMOUS_DEBUG','1') == '1'
ALLOWED_HOSTS = [name.strip() for name in os.environ.get('POSTHUMOUS_ALLOWED_HOSTS','localhost,127.0.0.1,[::1]').split(',') if name.strip()]

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'studio',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'posthumous.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'studio.context_processors.governor_indicator',
            ],
        },
    },
]

WSGI_APPLICATION = 'posthumous.wsgi.application'

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True

STATIC_URL = 'static/'
STATICFILES_DIRS = [BASE_DIR / 'studio' / 'static']

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# ---- Posthumous Media application settings ----

# Where generated content is written as publishable Markdown.
CONTENT_ROOT = BASE_DIR / 'content'

# Ollama connection.
OLLAMA_URL = os.environ.get('OLLAMA_URL', 'http://localhost:11434')

# Context window requested for generations (the model supports 131k; keep
# room for long memories while staying light on KV-cache RAM).
OLLAMA_NUM_CTX = int(os.environ.get('POSTHUMOUS_NUM_CTX', 32768))

# Max output tokens. A generous ceiling so no piece is ever cut off; the
# prompts treat length as a guideline, not a cage.
GENERATION_MAX_TOKENS = int(os.environ.get('POSTHUMOUS_MAX_TOKENS', 8192))

# Default generation model; overridable in the Settings tab.
DEFAULT_MODEL = os.environ.get('POSTHUMOUS_MODEL', 'gemma4:12b')

# Project-scoped offload request. A positive count above our models' layer
# counts requests all layers on GPU instead of inheriting shared CPU defaults.
OLLAMA_GPU_LAYERS = 999

# Model used for embeddings; keyword retrieval is the fallback.
EMBED_MODEL = os.environ.get('POSTHUMOUS_EMBED_MODEL', 'embeddinggemma')

# Memory assembly limits.
MEMORY_RECENT_ENTRIES = 10          # full text of the most recent generations
MEMORY_RECENT_SEANCE_MESSAGES = 8   # recent direct replies plus interviewer context
MEMORY_RETRIEVED_ENTRIES = 4        # older generations pulled by similarity
MEMORY_CORPUS_EXCERPTS = 3          # corpus excerpts pulled by similarity
EXCERPT_CHARS = 3200                # max characters per memory excerpt
RECENT_ENTRY_CHARS = 6000           # truncation per recent generation

# Compact web research supplied to a generation. Search snippets are intentionally
# small: enough to ground current facts and links without consuming the context window.
WEB_RESEARCH_RESULTS = int(os.environ.get('POSTHUMOUS_WEB_RESULTS', 6))
WEB_RESEARCH_MAX_CHARS = int(os.environ.get('POSTHUMOUS_WEB_CHARS', 5200))

# Finite memory operations use an explicit answer-generation policy. Operators
# can opt into provider thinking and allocate its shared output budget explicitly.
MEMORY_THINK = os.environ.get('POSTHUMOUS_MEMORY_THINK', 'false').lower() == 'true'
OLLAMA_STREAM_IDLE_TIMEOUT = float(os.environ.get('POSTHUMOUS_STREAM_IDLE_TIMEOUT', 120))
OLLAMA_OPERATION_TIMEOUT = float(os.environ.get('POSTHUMOUS_OPERATION_TIMEOUT', 600))

# Set to 'text' for providers/models without native tool declarations.
MEMORY_TOOL_PROTOCOL = os.environ.get('POSTHUMOUS_MEMORY_TOOL_PROTOCOL', 'native')

# Legacy compatibility flag. Web dispatch is retired; studio_worker owns queued
# background processing and still requires persisted owner authorization.
MEMORY_AUTO_DISPATCH = False

# All production provider requests pass the Governor. Override only in isolated unit tests.
GOVERNOR_ENABLED = True

# Installed explicitly by ops/install_cpu_aftercare.py. Tests can opt out without
# changing the production provider. No service is started by loading settings.
import json
CPU_AFTERCARE = None
_cpu_binding_file = BASE_DIR / 'ops' / 'runtime' / 'cpu-aftercare.json'
if os.environ.get('POSTHUMOUS_CPU_AFTERCARE', '1') != '0':
    if _cpu_binding_file.exists():
        try:
            CPU_AFTERCARE = json.loads(_cpu_binding_file.read_text())
        except (OSError, ValueError):
            CPU_AFTERCARE = {'unavailable': 'The installed CPU aftercare binding cannot be read.'}
    elif (BASE_DIR / 'ops/runtime/posthumous-studio-ollama-cpu.service').exists():
        CPU_AFTERCARE = {'unavailable': 'The installed CPU aftercare binding is missing; no fallback is permitted.'}

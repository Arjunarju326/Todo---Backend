import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

# Load .env file from backend or root
env_path = BASE_DIR / '.env'
if not env_path.exists():
    env_path = BASE_DIR.parent / '.env'
load_dotenv(dotenv_path=env_path)

def clean_env(key, default=""):
    val = os.getenv(key, default)
    if val is None:
        return default
    val = str(val).strip()
    if (val.startswith("'") and val.endswith("'")) or (val.startswith('"') and val.endswith('"')):
        val = val[1:-1]
    return val

PLATFORM = clean_env('PLATFORM', 'DEV')
DEBUG = PLATFORM == 'DEV'
IS_DEV = PLATFORM == 'DEV'

_DEV_SECRET_KEY = 'django-insecure-6u-&vm^ra+%_nf9oe18%1yqwqpst)dqq6eh3+-(69jfk$9jruh'
SECRET_KEY = clean_env('SECRET_KEY', _DEV_SECRET_KEY if IS_DEV else '')

allowed_hosts_str = clean_env('ALLOWED_HOSTS', '*' if IS_DEV else '')
if allowed_hosts_str == '*':
    ALLOWED_HOSTS = ['*']
else:
    ALLOWED_HOSTS = [h.strip() for h in allowed_hosts_str.split(',') if h.strip()]

# Application definition
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    
    # Third-party apps
    'corsheaders',
    'rest_framework',
    
    # Local apps
    'api.apps.ApiConfig',
]

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'api.middleware.LastActivityMiddleware',
]

ROOT_URLCONF = 'core.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'core.wsgi.application'
ASGI_APPLICATION = 'core.asgi.application'

# Database Configuration (PostgreSQL)
DB_NAME = clean_env('POSTGRES_DB', 'tododb')
DB_USER = clean_env('POSTGRES_USER', 'postgres')
DB_PASSWORD = clean_env('POSTGRES_PASSWORD', '123' if IS_DEV else '')
DB_HOST = clean_env('POSTGRES_HOST', '127.0.0.1')
DB_PORT = clean_env('POSTGRES_PORT', '5432')

if not IS_DEV:
    if not SECRET_KEY or SECRET_KEY.startswith('django-insecure-'):
        raise RuntimeError('SECRET_KEY must be set to a real production secret when PLATFORM is not DEV')
    if not DB_PASSWORD:
        raise RuntimeError('POSTGRES_PASSWORD must be set when PLATFORM is not DEV')
    if not ALLOWED_HOSTS or ALLOWED_HOSTS == ['*']:
        raise RuntimeError('ALLOWED_HOSTS must list real hosts when PLATFORM is not DEV')

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': DB_NAME,
        'USER': DB_USER,
        'PASSWORD': DB_PASSWORD,
        'HOST': DB_HOST,
        'PORT': DB_PORT,
    }
}

# Password validation
AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

# Internationalization
LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Asia/Kolkata'
USE_I18N = True
USE_TZ = True

# Static files
STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

def _csv_env(key, default=""):
    raw = clean_env(key, default)
    return [item.strip() for item in raw.split(',') if item.strip()]

_DEV_ORIGINS = 'http://127.0.0.1:3000,http://localhost:3000'
CORS_ALLOW_ALL_ORIGINS = False
CORS_ALLOW_CREDENTIALS = True
CORS_ALLOWED_ORIGINS = _csv_env('CORS_ALLOWED_ORIGINS', _DEV_ORIGINS if IS_DEV else '')
CSRF_TRUSTED_ORIGINS = _csv_env('CSRF_TRUSTED_ORIGINS', _DEV_ORIGINS if IS_DEV else '')

if not IS_DEV:
    if not CORS_ALLOWED_ORIGINS:
        raise RuntimeError('CORS_ALLOWED_ORIGINS must list required origins when PLATFORM is not DEV')
    if not CSRF_TRUSTED_ORIGINS:
        raise RuntimeError('CSRF_TRUSTED_ORIGINS must list required origins when PLATFORM is not DEV')

# Sessions (browser hits Next.js rewrite on same origin)
# USE_HTTPS=false when serving over plain HTTP (e.g. VPS :8090 without TLS)
USE_HTTPS = clean_env('USE_HTTPS', 'false' if IS_DEV else 'true').lower() in ('1', 'true', 'yes')
SESSION_COOKIE_NAME = 'dayflow_sessionid'
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
SESSION_COOKIE_SECURE = USE_HTTPS
CSRF_COOKIE_HTTPONLY = False
CSRF_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SECURE = USE_HTTPS

# Django REST Framework
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'api.authentication.CsrfSessionAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_RENDERER_CLASSES': [
        'rest_framework.renderers.JSONRenderer',
        'rest_framework.renderers.BrowsableAPIRenderer',
    ],
    'DEFAULT_THROTTLE_RATES': {
        'user': '180/min',
        'niva_chat': '40/min',
        'niva_search': '25/min',
    },
}

# Google Cloud Storage Configuration
GS_PROJECT_ID = clean_env('GS_PROJECT_ID', 'magnusforum-452015')
GS_BUCKET_NAME = clean_env('GS_BUCKET_NAME', 'magnus-placement-test')
GOOGLE_STORAGE_JSON_NAME = clean_env('GOOGLE_STORAGE_JSON_NAME', 'credential.json')
CURRENT_PLATFORM = clean_env('CURRENT_PLATFORM', 'DEV')

# Celery (optional — Niva proactive jobs). Falls back to `manage.py niva_proactive`.
CELERY_BROKER_URL = clean_env('CELERY_BROKER_URL', 'redis://127.0.0.1:6379/0')
CELERY_RESULT_BACKEND = clean_env('CELERY_RESULT_BACKEND', CELERY_BROKER_URL)
CELERY_TIMEZONE = TIME_ZONE
CELERY_TASK_DEFAULT_QUEUE = 'default'
CELERY_TASK_ROUTES = {
    'niva.extract_facts': {'queue': 'extraction'},
    'niva.update_summary': {'queue': 'extraction'},
    'niva.reindex_document': {'queue': 'extraction'},
    'niva.deep_research': {'queue': 'research'},
    'niva.run_watch': {'queue': 'research'},
    'niva.connector_sync': {'queue': 'sync'},
    'niva.proactive_evaluate': {'queue': 'proactive'},
    'niva.morning_briefings': {'queue': 'proactive'},
    'niva.evening_reviews': {'queue': 'proactive'},
    'niva.weekly_reviews': {'queue': 'proactive'},
    'niva.overdue_nudges': {'queue': 'proactive'},
    'niva.spend_alerts': {'queue': 'proactive'},
    'niva.telegram_update': {'queue': 'chat'},
}
CELERY_BEAT_SCHEDULE = {
    'niva-morning-briefings': {
        'task': 'niva.morning_briefings',
        'schedule': 900.0,  # every 15 minutes; task self-filters by user time
    },
    'niva-evening-reviews': {
        'task': 'niva.evening_reviews',
        'schedule': 900.0,
    },
    'niva-consolidate-memories': {
        'task': 'niva.consolidate_memories',
        'schedule': 86400.0,  # daily
    },
    'niva-activity-digests': {
        'task': 'niva.activity_digests',
        'schedule': 86400.0,  # daily — yesterday's activity → one digest line
    },
    'niva-weekly-reviews': {
        'task': 'niva.weekly_reviews',
        'schedule': 3600.0,  # hourly; task self-filters by weekday + once/day
    },
    'niva-overdue-nudges': {
        'task': 'niva.overdue_nudges',
        'schedule': 3600.0,  # at most one overdue nudge per user per day
    },
    'niva-spend-alerts': {
        'task': 'niva.spend_alerts',
        'schedule': 3600.0,  # only when finance rules fire; once/day max
    },
    'niva-proactive-v2': {
        'task': 'niva.proactive_evaluate',
        'schedule': 1800.0,  # policy enforces quiet hours, caps, cooldowns
    },
    'niva-housekeeping': {
        'task': 'niva.housekeeping',
        'schedule': 86400.0,
    },
}


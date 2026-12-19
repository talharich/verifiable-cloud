import os, yaml

CFG = yaml.safe_load(open(os.environ.get("VC_CONFIG", "control/config.yaml")))

# Per-machine values without editing the YAML (e.g. API on another port, MinIO credentials from
# infra/.env). An empty or unset variable keeps the YAML value.
for _env, _key in (("VC_API_URL", "api_url"), ("VC_REDIS_URL", "redis_url"),
                   ("VC_S3_ACCESS_KEY", "s3_access_key"), ("VC_S3_SECRET_KEY", "s3_secret_key"),
                   ("VC_BANK_URL", "bank_url")):
    if os.environ.get(_env):
        CFG[_key] = os.environ[_env]

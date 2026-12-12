import os, yaml

CFG = yaml.safe_load(open(os.environ.get("VC_CONFIG", "control/config.yaml")))

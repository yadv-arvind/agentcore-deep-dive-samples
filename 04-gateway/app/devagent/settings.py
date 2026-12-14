# ---- settings.py  (every later file starts with: from settings import settings) ----
import os, yaml
from types import SimpleNamespace
from dotenv import load_dotenv

load_dotenv()                                   # no-op in the deployed container
_res = yaml.safe_load(open(os.environ.get("PITWALL_RESOURCES", "resources.yaml")))

def env(name):
    v = os.environ.get(name)
    if not v:
        raise SystemExit(f"Missing environment variable {name}. Copy .env.example to .env and fill it in.")
    return v

settings = SimpleNamespace(
    region=env("AWS_REGION"),
    model_id=_res["model_id"],
    github=SimpleNamespace(**_res["github"]),
    git=SimpleNamespace(**_res["git"]),
    ci=SimpleNamespace(**_res["ci"]),
    code_interpreter=SimpleNamespace(**_res["code_interpreter"]),
    memory=SimpleNamespace(**_res["memory"]),
    limits=SimpleNamespace(**_res["limits"]),
    # The deployed stack sets MEMORY_DEVAGENT_MEMORY_ID on the runtime. Set it yourself for local runs.
    # Without it the job runs with memory off.
    memory_id=os.environ.get("MEMORY_DEVAGENT_MEMORY_ID") or os.environ.get("MEMORY_ID"),
    # The CLI sets AGENTCORE_GATEWAY_<NAME>_URL on the runtime for each gateway in agentcore.json.
    gateway_url=os.environ.get("AGENTCORE_GATEWAY_DEVTOOLS_URL"),
    # The stack sets these two. A local run needs them set to the deployed values.
    git_proxy_url=os.environ.get("GIT_PROXY_URL"),
    job_credentials_table=os.environ.get("JOB_CREDENTIALS_TABLE"),
)
# The stack's VPC-mode interpreter, when deployed. Without it the job uses the identifier in resources.yaml.
settings.code_interpreter.identifier = os.environ.get("CODE_INTERPRETER_ID") or settings.code_interpreter.identifier

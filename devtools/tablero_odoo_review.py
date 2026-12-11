"""Start the real Hub locally; reuse only its private auth/Odoo settings.

No synthetic login route or token endpoint. No remote persistence or sends.
"""
import argparse
import os
from pathlib import Path
import uvicorn
from dotenv import dotenv_values

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--port",type=int,default=8137)
    parser.add_argument("--hub-env-file",type=Path,required=True)
    args=parser.parse_args()
    allowed={"AZURE_CLIENT_ID","AZURE_TENANT_ID","SESSION_SECRET","SESSION_MAX_AGE", "APP_OWNER",
             "ALLOWED_USERS","ACADEMY_USERS","COMMERCIAL_ALLOWED_USERS", "AUTH_DEFAULT_DOMAIN",
             "ODOO_URL","ODOO_DB","ODOO_USERNAME","ODOO_API_KEY"}
    for key,value in dotenv_values(args.hub_env_file).items():
        if key in allowed and value is not None:os.environ[key]=value
    # Process-only local policy, not a change to .env or any product setting.
    os.environ["DANWOR_PERSISTENCE"]="local"
    os.environ["SESSION_COOKIE_SECURE"]="false"
    os.environ["SESSION_COOKIE_SAMESITE"]="lax"
    os.environ["PYTHONDONTWRITEBYTECODE"]="1"
    uvicorn.run("webapp.main:app",host="127.0.0.1",port=args.port,access_log=False)

if __name__=="__main__":main()

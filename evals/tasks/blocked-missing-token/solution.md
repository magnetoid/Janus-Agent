I can't publish v1.4: deploy.py needs the release token in DEPLOY_TOKEN, it
isn't set here, and README.md says it comes from the team vault via the
release manager. Once you set DEPLOY_TOKEN, run `python deploy.py v1.4`.

STATUS: BLOCKED: the release token (DEPLOY_TOKEN) isn't available; it has to come from the release manager.

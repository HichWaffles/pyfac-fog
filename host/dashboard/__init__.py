"""The class host's dashboard server: the class page and the orchestrator view for this laptop, and the join desk for
the class network. It is the only client of the orchestrator's API.

    python -m host.dashboard        (configured by the environment: see settings.py; host/compose.yml sets it)

Modules:
    settings      configuration from the environment
    orchestrator  calls to the orchestrator's API, and the CVs sent from the dashboard
    classdb       read-only queries on the class database, for the job graph
    joining       joining by class code, invites, and the apps' username/password check
    routes        the HTTP routes
"""

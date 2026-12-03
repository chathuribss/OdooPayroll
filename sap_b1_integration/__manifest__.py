{
    "name": "SAP B1 Integration",
    "version": "17.0.1.0.1",
    "category": "Accounting/Accounting",
    "sequence": 2,
    "summary": "Post the salary distribution journal entries to SAP Business One (Service Layer)",
    "description": """
SAP Business One Integration
============================
* SAP B1 Service Layer login configuration with connection test.
* Session management (session re-used until it expires, automatic re-login).
* API log of every request and response sent to SAP.
* Post the journal entries of a validated salary distribution to SAP B1
  (one journal entry per salary rule, SYS Code, Project and SBU on each line),
  with duplicate protection and retry of failed entries.
""",
    "author": "Perfect Business Solution Services (Pvt) Ltd",
    "website": "https://www.perfectbss.com",
    "license": "OPL-1",
    "depends": ["mail", "salary_distribution"],
    "external_dependencies": {"python": ["requests"]},
    "data": [
        "security/ir.model.access.csv",
        "data/ir_cron_data.xml",
        "views/sap_connection_views.xml",
        "views/sap_session_views.xml",
        "views/sap_api_log_views.xml",
        "views/sap_journal_entry_views.xml",
        "views/salary_distribution_views.xml",
        "views/menus.xml",
    ],
    "application": True,
    "installable": True,
    "auto_install": False,
}

from apscheduler.schedulers.background import BackgroundScheduler
from auth import TokenManager

def setup_scheduler(environment="betatest"):
    """
    Initialise and start a background scheduler for token refresh.

    Behaviour:
        - Creates a TokenManager for the given environment.
        - Schedules 'TokenManager.refresh_access_token()' every 55 minutes.
        - Starts an APScheduler 'BackgroundScheduler'.

    Args:
        environment: The target environment ('betatest' or 'prod'). Defaults to 'betatest'.

    Returns:
        tuple[BackgroundScheduler, TokenManager]: The scheduler (started) and a TokenManager instance.
    """
    scheduler = BackgroundScheduler()

    # Pass the selected environment through to TokenManager
    token_manager = TokenManager(environment=environment)

    scheduler.add_job(token_manager.refresh_access_token, 'interval', minutes=55)

    scheduler.start()

    return scheduler, token_manager

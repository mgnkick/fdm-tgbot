from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    bot_token: str
    database_url: str
    app_timezone: str = "Etc/GMT-5"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_from_name: str = "fdm.freedom1.ru"
    smtp_use_tls: bool = True
    link_code_ttl_minutes: int = 10
    link_code_max_attempts: int = 5
    admin_emails: str = "mgn.kick@gmail.com,volume72@bk.ru"
    app_base_url: str = "https://fdm.freedom1.ru"

    @property
    def configured_admin_emails(self) -> set[str]:
        return {part.strip().lower() for part in self.admin_emails.split(",") if part.strip()}

settings = Settings()

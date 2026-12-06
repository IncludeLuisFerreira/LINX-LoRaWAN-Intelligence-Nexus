from pydantic_settings import BaseSettings, SettingsConfigDict


class AgentSettings(BaseSettings):
    # Chave pública RS256 usada para validar JWTs emitidos pelo SaaS.
    jwt_public_key: str = ""
    # Segredo de infraestrutura compartilhado com o SaaS (#84). Não é um JWT
    # de usuário e nunca deve ser enviado ao browser.
    service_token: str = ""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow


PROJECT_ROOT = Path(__file__).resolve().parents[1]

OAUTH_CLIENT_FILE = PROJECT_ROOT / "credentials" / "oauth_client.json"
TOKEN_FILE = PROJECT_ROOT / "credentials" / "token.json"

SCOPES = [
    "https://www.googleapis.com/auth/drive",
]


def main():
    if not OAUTH_CLIENT_FILE.exists():
        raise FileNotFoundError(f"Не найден файл: {OAUTH_CLIENT_FILE}")

    flow = InstalledAppFlow.from_client_secrets_file(
        OAUTH_CLIENT_FILE,
        scopes=SCOPES,
    )

    credentials = flow.run_local_server(
        host="localhost",
        port=8080,
        authorization_prompt_message=(
            "Открой эту ссылку в браузере:\n{url}\n"
        ),
        success_message=(
            "Авторизация успешна. Можно закрыть эту вкладку."
        ),
        open_browser=True,
        prompt="consent",
    )

    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)

    with open(TOKEN_FILE, "w", encoding="utf-8") as file:
        file.write(credentials.to_json())

    print(f"OAuth token сохранён: {TOKEN_FILE}")


if __name__ == "__main__":
    main()
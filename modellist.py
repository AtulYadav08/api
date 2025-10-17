import requests

OLLAMA_URL = "https://6qlr3gnchnehin-11434.proxy.runpod.net"

def list_models():
    url = f"{OLLAMA_URL}/api/tags"
    try:
        response = requests.get(url)
        response.raise_for_status()
        data = response.json()
        print("Available Models:")
        for model in data.get("models", []):
            print(f"- {model['name']}")
    except requests.exceptions.RequestException as e:
        print("Error:", e)

if __name__ == "__main__":
    list_models()

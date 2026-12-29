"""Quick connectivity check for configured LLM provider."""
import asyncio

from app import llm


async def main():
    print(llm.mode())
    if llm.available():
        print(await llm.ask_json('Reply with {"ok": true}', "ping"))
    else:
        print("No API key found. Put GEMINI_API_KEY (or OPENAI_API_KEY) in .env")


if __name__ == "__main__":
    asyncio.run(main())


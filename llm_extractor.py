import os
import json
from dotenv import load_dotenv

load_dotenv()

LLM_PROVIDER = os.getenv("LLM_PROVIDER", "gemini")

def extract_complaint_details(description: str) -> dict:
    prompt = f"""Classify this hostel complaint.
Return ONLY valid JSON in this exact format: {{"category": "...", "priority": "..."}}
category must be one of: electrical, plumbing, internet, furniture, cleanliness, other
priority must be one of: low, medium, high

Complaint: {description}"""

    if LLM_PROVIDER == "gemini":
        return _call_gemini(prompt)
    elif LLM_PROVIDER == "claude":
        return _call_claude(prompt)

def _call_gemini(prompt: str) -> dict:
    import google.generativeai as genai
    genai.configure(api_key=os.getenv("GEMINI_API_KEY"))
    model = genai.GenerativeModel("gemini-3.1-flash-lite")
    response = model.generate_content(prompt)
    text = response.text.strip().strip("```json").strip("```").strip()
    return json.loads(text)

def _call_claude(prompt: str) -> dict:
    import anthropic
    client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
    response = client.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=100,
        messages=[{"role": "user", "content": prompt}]
    )
    return json.loads(response.content[0].text.strip())

def analyze_feedback(feedback_text: str) -> dict:
    prompt = f"""A student was told their hostel complaint was resolved. Read their feedback and determine if the issue is actually fixed.
Return ONLY valid JSON in this exact format: {{"resolved": true, "reason": "..."}}
resolved must be a boolean (true or false)
reason should be a short explanation (under 10 words)

Student feedback: {feedback_text}"""

    if LLM_PROVIDER == "gemini":
        return _call_gemini(prompt)
    elif LLM_PROVIDER == "claude":
        return _call_claude(prompt)
    
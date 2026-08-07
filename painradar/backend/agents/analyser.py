import json
import logging
import os
import re
from pathlib import Path

from dotenv import load_dotenv
from groq import Groq

# Resolve the env file relative to this package, not the working directory.
load_dotenv(dotenv_path=Path(__file__).resolve().parents[1] / ".env")

logger = logging.getLogger("nichemind")


def _build_prompt(niche_data: dict) -> str:
	return (
		"You are an India-first market research analyst. Analyze the pain points in the data "
		"and return only valid JSON with the schema provided. Respond with raw JSON only, no markdown, no explanation, no code fences.\n\n"
		"Schema:\n"
		"{\n"
		"  \"pain_points\": [\n"
		"    {\n"
		"      \"title\": \"string\",\n"
		"      \"description\": \"string\",\n"
		"      \"score\": \"<number 0-10, judged from the evidence>\"\n"
		"    }\n"
		"  ],\n"
		"  \"opportunity\": \"string (2-3 sentences about the market opportunity in India)\",\n"
		"  \"build_recommendation\": {\n"
		"    \"title\": \"string\",\n"
		"    \"description\": \"string\"\n"
		"  },\n"
		"  \"overall_score\": \"<number 0-10>\",\n"
		"  \"scores\": {\n"
		"    \"pain_intensity\": \"<number 0-10>\",\n"
		"    \"market_size\": \"<number 0-10>\",\n"
		"    \"competition_gap\": \"<number 0-10>\"\n"
		"  },\n"
		"  \"market_data\": {\n"
		"    \"tam_estimate\": \"<TAM in INR Cr or Lakh, derived from this niche>\",\n"
		"    \"target_users\": \"<user count and who they are, specific to this niche>\",\n"
		"    \"maturity\": \"<one of: Nascent, Early stage, Growth stage, Mature>\"\n"
		"  },\n"
		"  \"competitors\": {\n"
		"    \"existing_solutions\": \"one sentence about what exists today\",\n"
		"    \"your_advantage\": \"one sentence about the India-first advantage\",\n"
		"    \"gap_to_fill\": \"one sentence about the specific gap\"\n"
		"  }\n"
		"}\n\n"
		"Data:\n"
		f"{json.dumps(niche_data, ensure_ascii=False)}"
	)


def _extract_json(text: str):
	match = re.search(r"\{.*\}", text, re.DOTALL)
	if match:
		return json.loads(match.group())
	# If no brackets found, maybe it's just raw json
	try:
		return json.loads(text)
	except Exception:
		raise ValueError("No JSON found in response")


def analyze_niche(niche_data: dict):
	if not niche_data:
		return {"error": "No niche data provided"}

	posts = []
	if isinstance(niche_data, dict):
		posts = niche_data.get("reddit", []) or []
	posts = posts[:15]
	trimmed_posts = []
	for post in posts:
		if not isinstance(post, dict):
			continue
		trimmed_posts.append(
			{
				"title": post.get("title", ""),
				"body": post.get("body", ""),
				"source_api": post.get("source_api", ""),
			}
		)

	prepared_data = {"niche": niche_data.get("niche"), "reddit": trimmed_posts}
	prompt = _build_prompt(prepared_data)
	rough_tokens = len(prompt) // 4
	if rough_tokens > 10000:
		trimmed_posts = trimmed_posts[:10]
		prepared_data = {"niche": niche_data.get("niche"), "reddit": trimmed_posts}
		prompt = _build_prompt(prepared_data)

	api_key = os.getenv("GROQ_API_KEY")
	if not api_key or api_key == "your_key_here":
		logger.warning("GROQ_API_KEY not set; returning raw scraped evidence without AI analysis")
		return _raw_evidence_only(niche_data.get("niche", "niche"), posts)

	client = Groq(api_key=api_key)

	try:
		response = client.chat.completions.create(
			model="llama-3.3-70b-versatile",
			messages=[
				{
					"role": "system",
					"content": (
						"You are an India-first market research analyst. Respond with raw JSON only, no markdown, no explanation, no code fences. "
						"Keep the JSON schema identical to the prompt. Enforce these rules strictly. "
						"If a rule is violated, fix it before responding.\n\n"
						"RULE 0 - GROUND EVERYTHING IN THE SUPPLIED DATA: Every pain point must trace "
						"back to the posts given in the Data section. Do not invent pain points that the "
						"evidence does not support. If the evidence is thin, return fewer pain points "
						"rather than padding the list.\n\n"
						"RULE 1 - SPECIFIC PAIN TITLES: Every pain title must name who is affected, "
						"where in India, and the concrete cost or failure rate implied by the evidence. "
						"Format: '<who> in <city/state/region> ... INR <amount> ... <number>% ...'. "
						"Derive the figures from the supplied posts wherever possible; do not copy any "
						"number from these instructions.\n\n"
						"RULE 2 - OPPORTUNITY WITH REASONING: Detail the India market size and the gap "
						"in 2-3 sentences, reasoning from the evidence.\n\n"
						"RULE 3 - BUILD RECOMMENDATION: Must include a product name, who pays, the "
						"pricing model, and a Year 1 target, all specific to this niche.\n\n"
						"RULE 4 - MARKET & COMPETITORS: Provide realistic, niche-specific estimates for India. "
						"TAM must be in INR (Cr/Lakh). Target users must be specific to the India niche. "
						"Competitor analysis must compare against what exists in India today.\n\n"
						"RULE 5 - NO TEMPLATE VALUES: The schema shows types in angle brackets, not values. "
						"Never echo a placeholder or any example figure. Every number must be your own "
						"estimate for this specific niche."
					),
				},
				{"role": "user", "content": prompt},
			],
			temperature=0.2,
		)
		content = response.choices[0].message.content.strip()
		try:
			return _extract_json(content)
		except (ValueError, json.JSONDecodeError) as exc:
			logger.warning("Groq response was not valid JSON: %s", exc)
			return _raw_evidence_only(niche_data.get("niche", "niche"), posts)
	except Exception as exc:
		logger.exception("Groq API call failed: %s", exc)
		return _raw_evidence_only(niche_data.get("niche", "niche"), posts)


def _raw_evidence_only(niche: str, posts: list) -> dict:
	"""AI analysis is unavailable. Return the scraped evidence verbatim and
	leave every judgement field empty rather than inventing market figures.
	Callers must check `analysis_available`."""
	pain_points = []
	for post in posts[:10]:
		title = (post.get("title") or "").strip()
		if not title:
			continue
		pain_points.append(
			{
				"title": title,
				"description": (post.get("body") or "").strip(),
				"score": None,
				"source": post.get("source"),
				"source_api": post.get("source_api"),
			}
		)

	return {
		"analysis_available": False,
		"reason": "AI analysis unavailable; showing raw scraped evidence only.",
		"niche": niche,
		"pain_points": pain_points,
		"opportunity": "",
		"build_recommendation": {"title": "", "description": ""},
		"overall_score": None,
		"scores": {"pain_intensity": None, "market_size": None, "competition_gap": None},
		"market_data": {"tam_estimate": None, "target_users": None, "maturity": None},
		"competitors": {"existing_solutions": None, "your_advantage": None, "gap_to_fill": None},
	}


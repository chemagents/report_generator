import re
import json
import httpx


async def scrape_chatgpt_share(url: str) -> str:
    """Extract deep research content from a shared ChatGPT conversation using curl/httpx.

    The conversation data is embedded in the HTML as a serialized React Router stream
    inside a <script> tag. No browser needed.
    """
    async with httpx.AsyncClient(timeout=45.0, follow_redirects=True) as client:
        resp = await client.get(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        resp.raise_for_status()
        html = resp.text

    # Find the script containing streamController.enqueue with the conversation data
    scripts = re.findall(r'<script[^>]*>(.*?)</script>', html, re.DOTALL)

    for script in scripts:
        match = re.search(r'\.enqueue\("(.+)"\)', script)
        if not match:
            continue

        try:
            # Decode the JSON-escaped string
            decoded = json.loads('"' + match.group(1) + '"')
            data = json.loads(decoded)
        except (json.JSONDecodeError, Exception):
            continue

        # Search the array for the deep research payload
        for item in data:
            if not isinstance(item, str) or len(item) < 1000:
                continue
            try:
                obj = json.loads(item)
            except (json.JSONDecodeError, TypeError):
                continue

            # Deep research results have report_message
            if isinstance(obj, dict) and "report_message" in obj:
                msg = obj["report_message"]
                parts = msg.get("content", {}).get("parts", [])
                if parts and isinstance(parts[0], str) and len(parts[0]) > 100:
                    return _clean_chatgpt_citations(parts[0])

            # Regular conversations have mapping -> messages
            if isinstance(obj, dict) and "mapping" in obj:
                return _extract_from_mapping(obj["mapping"])

    # Fallback: find long text in the array items directly (non-deep-research convos)
    for script in scripts:
        match = re.search(r'\.enqueue\("(.+)"\)', script)
        if not match:
            continue
        try:
            decoded = json.loads('"' + match.group(1) + '"')
            data = json.loads(decoded)
        except:
            continue

        # Collect all substantial strings that look like content
        texts = []
        for item in data:
            if isinstance(item, str) and len(item) > 500:
                # Skip JSON blobs
                if item.strip().startswith('{') or item.strip().startswith('['):
                    continue
                texts.append(item)
        if texts:
            return max(texts, key=len)

    raise ValueError(
        "Could not extract conversation content from the shared link. "
        "The page structure may have changed. Try pasting the text directly."
    )


def _clean_chatgpt_citations(text: str) -> str:
    """Remove ChatGPT's internal citation markers like \ue200cite\ue202...\ue201"""
    # Remove citation markers: \ue200cite\ue202...\ue201
    text = re.sub(r'\ue200cite\ue202[^\ue201]*\ue201', '', text)
    # Remove other special Unicode markers
    text = re.sub(r'[\ue200-\ue2ff]+', '', text)
    return text.strip()


def _extract_from_mapping(mapping: dict) -> str:
    """Extract assistant messages from a ChatGPT conversation mapping."""
    assistant_texts = []
    for node_id, node in mapping.items():
        msg = node.get("message")
        if not msg:
            continue
        if msg.get("author", {}).get("role") != "assistant":
            continue
        parts = msg.get("content", {}).get("parts", [])
        for part in parts:
            if isinstance(part, str) and len(part) > 100:
                assistant_texts.append(part)

    if not assistant_texts:
        raise ValueError("No assistant messages found in conversation")

    return _clean_chatgpt_citations(max(assistant_texts, key=len))


async def scrape_claude_share(url: str) -> str:
    """Extract content from a shared Claude conversation."""
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
        resp = await client.get(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            },
        )
        resp.raise_for_status()
        html = resp.text

    # Claude shared conversations may embed data in script tags too
    # Try to find JSON data
    scripts = re.findall(r'<script[^>]*>(.*?)</script>', html, re.DOTALL)
    for script in scripts:
        if '"assistant"' in script and len(script) > 1000:
            try:
                data = json.loads(script)
                # Navigate Claude's data structure
                if isinstance(data, dict):
                    # Look for message content recursively
                    text = _find_longest_text(data)
                    if text and len(text) > 100:
                        return text
            except json.JSONDecodeError:
                continue

    raise ValueError(
        "Could not extract content from Claude shared link. "
        "Try pasting the text directly."
    )


def _find_longest_text(obj, depth=0) -> str:
    """Recursively find the longest text string in a nested structure."""
    if depth > 10:
        return ""
    if isinstance(obj, str):
        return obj
    longest = ""
    if isinstance(obj, dict):
        for v in obj.values():
            t = _find_longest_text(v, depth + 1)
            if len(t) > len(longest):
                longest = t
    elif isinstance(obj, list):
        for item in obj:
            t = _find_longest_text(item, depth + 1)
            if len(t) > len(longest):
                longest = t
    return longest


async def scrape_url(url: str) -> str:
    """Route to the appropriate scraper based on URL domain."""
    if "chatgpt.com" in url or "chat.openai.com" in url:
        return await scrape_chatgpt_share(url)
    elif "claude.ai" in url:
        return await scrape_claude_share(url)
    else:
        # Generic: fetch and return body text
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            # Strip HTML tags for plain text
            text = re.sub(r'<[^>]+>', ' ', resp.text)
            text = re.sub(r'\s+', ' ', text).strip()
            return text

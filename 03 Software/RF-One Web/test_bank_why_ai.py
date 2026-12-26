"""Unit tests for Bank WHY AI suggestions; no AWS account/network needed."""
import json
from bank_why_ai import _parse_suggestions, suggest_why, WhyAIUnavailable


class FakeBedrock:
    def __init__(self, result):
        self.result = result
        self.calls = []
    def converse(self, **kwargs):
        self.calls.append(kwargs)
        return {"stopReason": "end_turn", "output": {"message": {"content": [
            {"text": json.dumps(self.result)}
        ]}}}


def run():
    catalog = {
        64: {"name": "Owner Personal — Home", "code": "OWNER_PERSONAL_HOME",
             "description": "Personal household expenses for the owner.", "what": "Owner Expenses"},
        69: {"name": "Owner Personal — Other", "code": "OWNER_PERSONAL_OTHER",
             "description": "Other personal expenses.", "what": "Owner Expenses"},
        98: {"name": "Moving & Hauling Services", "code": "MOVING_HAULING_SERVICES",
             "description": "Moving equipment between restaurants.", "what": "Operating Expense"},
    }
    client = FakeBedrock({"suggestions": [
        {"id": 64, "reason": "Il trasloco riguarda la casa privata, non il ristorante."},
        {"id": 98, "reason": "Adatta soltanto al trasloco di attrezzature aziendali."},
        {"id": 9999, "reason": "This is not in Bank."},
        {"id": 64, "reason": "Duplicate"},
    ]})
    result = suggest_why("Dimmi il miglior WHY per un trasloco privato", catalog, client=client)
    assert result == [
        {"id": 64, "reason": "Il trasloco riguarda la casa privata, non il ristorante."},
        {"id": 98, "reason": "Adatta soltanto al trasloco di attrezzature aziendali."},
    ], result
    assert client.calls[0]["modelId"]
    assert client.calls[0]["inferenceConfig"]["maxTokens"] == 420
    assert "trasloco privato" in client.calls[0]["messages"][0]["content"][0]["text"]
    assert set(json.loads(client.calls[0]["messages"][0]["content"][0]["text"])["available_why"][0]) == {
        "id", "title", "code", "description", "what"
    }
    assert _parse_suggestions('{"suggestions":[{"id":9999,"reason":"invented"}]}', {64}) == []
    assert _parse_suggestions('{"suggestions":[{"id":64,"reason":"okay"}]}', {64})[0]["id"] == 64
    assert _parse_suggestions('{"suggestions":[{"id":true,"reason":"no"}]}', {64}) == []
    try:
        suggest_why(" ", catalog, client=client)
        raise AssertionError("Empty question accepted")
    except ValueError:
        pass
    try:
        suggest_why("x" * 501, catalog, client=client)
        raise AssertionError("Oversized question accepted")
    except ValueError:
        pass
    try:
        _parse_suggestions("not json", {64})
        raise AssertionError("Malformed JSON accepted")
    except WhyAIUnavailable:
        pass
    print("BANK_WHY_AI_UNIT_TESTS_PASS")


if __name__ == "__main__":
    run()

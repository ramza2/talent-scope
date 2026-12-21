"""Offline-only private E3E composer. No CLI, credentials, marker I/O or launch."""
from hashlib import sha256

E3E = "91b21ed57f5c6ce2f3eb8ebe5283bea53382a9d94e3ed4aae154b5c78b6e9d7e"
RUNNER = "791fe599fc903b4900017e5acef0c75cc01dfadb863a4eadcc25b43cce599e83"
GATE = "6e514cd1144b20e6bdc744a3403952f956c16c408239c28c7759b4cb6a0a3b77"


def _once(text, old, new):
    if text.count(old) != 1:
        raise ValueError("E3E_ANCHOR_CHANGED")
    return text.replace(old, new)


def _body(text, tag):
    return text.split("<<'" + tag + "'", 1)[1].split("\n", 1)[1].split("\n" + tag + "\n", 1)[0] + "\n"


def _digest(text):
    return sha256(text.encode()).hexdigest()


def _runner(source):
    # Import during isolated prepare, before any approval could be consumed.
    source = _once(source, "    from app.ai.providers.llm import OpenAICompatibleLLMProvider",
                   """    from app.ai.providers.isolated_trace import IsolatedTrace
    trace=IsolatedTrace(emit)
    from app.ai.providers.llm import OpenAICompatibleLLMProvider""")
    source = _once(source, "                result=super().transcribe_image(**kw)\n"
                   "                if not result.strip(): gate.deny('VLM_EMPTY_RESPONSE')",
                   """                with trace.call('vlm', kw.get('log_context') or {}):
                    result=super().transcribe_image(**kw)
                    if not result.strip(): gate.deny('VLM_EMPTY_RESPONSE')""")
    source = _once(source, "vlm=VLM(cfg))", "vlm=VLM(cfg),isolated_trace=trace)")
    return _once(source, "        passed=all(v=='PASS' for v in results.values())",
                 "        passed=trace.first is None and all(v=='PASS' for v in results.values())")


def _reports(text):
    text = _once(text, "    cert=one('FINAL_CERTIFICATION_QUALITY')",
                 """    if 'FINAL_CERTIFICATION_QUALITY: UNVERIFIED' in lines:
        print('E3E_CERTIFICATION: UNVERIFIED')
        raise SystemExit(1)
    cert=one('FINAL_CERTIFICATION_QUALITY')""")
    text = _once(text, "    live=one('LIVE_ANALYSIS_RESULT');embed=one('EMBEDDING_ISOLATION')",
                 """    live=one('LIVE_ANALYSIS_RESULT')
    if any(x.startswith('ISOLATED_FIRST_FAILURE: ') for x in lines):
        print('E3E_PRIMARY_FAILURE: PROVIDER')
        raise SystemExit(1)
    if live.get('status') != 'REVIEWING' or live.get('persisted_status') != 'REVIEWING':
        print('E3E_PRIMARY_FAILURE: ANALYSIS')
        raise SystemExit(1)
    embed=one('EMBEDDING_ISOLATION')""")
    text = _once(text, "        assert len(rows)==1 and isinstance(rows[0][1],dict)",
                 """        assert len(rows)==1
        if not isinstance(rows[0][1],dict) or type(rows[0][1].get('projects')) is not list:
            print('E3E_PROJECT_AUDIT: UNVERIFIED_CANDIDATE')
            raise SystemExit(1)""")
    # Account even on failure for aggregate timings. Stop before project SQL on
    # incomplete live/quality receipts. Never replace the earliest failed stage.
    start = text.index("STAGE=project_audit\n")
    end = text.index("STAGE=live_result\n", start)
    text = text[:start] + """if grep -q '^ISOLATED_FIRST_FAILURE: ' "$EVIDENCE/live-replay.log"; then
  STAGE=provider_failure
  echo 'E3E_PROJECT_AUDIT: UNVERIFIED'
  exit 1
fi
""" + text[end:]
    return _once(text, "STAGE=project_result\n", """STAGE=project_audit
check_isolation
project_audit result | tee "$EVIDENCE/project-quality.log"
STAGE=project_result
""")


def compose(original: bytes) -> bytes:
    """Build for review. Retains every external target/approval pin, including old image."""
    if sha256(original).hexdigest() != E3E:
        raise ValueError("E3E_TEMPLATE_CHANGED")
    text = original.decode()
    old = _body(text, "V49E1_RUNNER_PY")
    gate = text.split('v49e3d_isolated_gate.py" <<\'E3D_MODULE\'\n', 1)[1].split(
        "\nE3D_MODULE\n", 1)[0] + "\n"
    if (_digest(old), _digest(gate)) != (RUNNER, GATE):
        raise ValueError("E3E_COMPONENT_CHANGED")
    updated = _runner(old)
    pinned = _once(gate, RUNNER, _digest(updated))
    text = _once(_once(_once(text, old, updated), gate, pinned), GATE, _digest(pinned))
    text = _reports(text)
    for tag in ("V49E1_RUNNER_PY", "E3E_PROJECT", "E3E_ACCOUNT"):
        compile(_body(text, tag), tag, "exec")
    return text.encode()

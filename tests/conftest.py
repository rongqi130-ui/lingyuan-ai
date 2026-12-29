# 测试公共配置：自动移除进程中的真实 Groq Key，防止回归测试意外使用开发者的付费额度。
"""Never spend a developer's real Groq quota during regression tests."""
# 测试框架：fixture 准备公共环境，assert 检查实际结果是否符合预期。
import pytest


@pytest.fixture(autouse=True)
def disable_live_groq(monkeypatch):
    monkeypatch.delenv('GROQ_API_KEY', raising=False)
    monkeypatch.delenv('LLM_MODEL_ADMIN_TOKEN', raising=False)

"""Xây dựng ngữ cảnh theo vai trò (Role-scoped Context & Authorized Tool Schemas)."""

from __future__ import annotations

from typing import Any

from app.core.roles import RoleCode
from app.modules.ai.access import AIAuthContext
from app.modules.ai.access.tool_permission import TOOL_REGISTRY
from app.modules.ai.prompts.conversation_prompt import CONVERSATION_GUIDE
from app.modules.ai.prompts.executive_prompt import EXECUTIVE_SYSTEM_PROMPT
from app.modules.ai.prompts.governance_prompt import GOVERNANCE_SYSTEM_PROMPT
from app.modules.ai.prompts.manager_prompt import MANAGER_SYSTEM_PROMPT
from app.modules.ai.prompts.staff_prompt import STAFF_SYSTEM_PROMPT


def select_role_system_prompt(auth: AIAuthContext) -> str:
    """Chọn system prompt phù hợp với vai trò đã xác thực của người dùng."""
    if RoleCode.VIEWER in auth.roles:
        return EXECUTIVE_SYSTEM_PROMPT
    if RoleCode.DATA_ADMIN in auth.roles or RoleCode.ADMIN in auth.roles:
        return GOVERNANCE_SYSTEM_PROMPT
    if auth.roles & {
        RoleCode.ACADEMIC_MANAGER,
        RoleCode.ADMISSIONS_MANAGER,
        RoleCode.HR_MANAGER,
    }:
        return MANAGER_SYSTEM_PROMPT
    return STAFF_SYSTEM_PROMPT


def select_conversational_system_prompt(auth: AIAuthContext, context_notes: list[str]) -> str:
    """Prompt vai trò + hướng dẫn trò chuyện + ngữ cảnh đã xác thực (vd: học kỳ đã công bố)."""
    prompt = select_role_system_prompt(auth) + CONVERSATION_GUIDE
    if context_notes:
        prompt += "\n\nNgữ cảnh hiện tại (đã được hệ thống xác minh):\n" + "\n".join(
            f"- {note}" for note in context_notes
        )
    return prompt


# Tham số kỹ thuật nội bộ: LLM không cần và không nên tự chọn.
_HIDDEN_TOOL_ARGS = frozenset({"dataset_id", "scope", "limit"})


def _simplify_json_schema(node: Any) -> Any:
    """Bỏ `title`, gộp `anyOf [X, null]` thành X để model miễn phí đọc schema dễ hơn."""
    if isinstance(node, dict):
        any_of = node.get("anyOf")
        if isinstance(any_of, list):
            non_null = [s for s in any_of if not (isinstance(s, dict) and s.get("type") == "null")]
            if len(non_null) == 1:
                merged = {k: v for k, v in node.items() if k != "anyOf"}
                merged.update(non_null[0])
                node = merged
        return {k: _simplify_json_schema(v) for k, v in node.items() if k != "title"}
    if isinstance(node, list):
        return [_simplify_json_schema(v) for v in node]
    return node


def _tool_parameters(
    tool_name: str, published_periods: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    from app.modules.ai.service import tool_args_model

    model = tool_args_model(tool_name)
    if model is None:
        return {"type": "object", "properties": {}}
    schema = _simplify_json_schema(model.model_json_schema())
    properties = {
        k: v for k, v in schema.get("properties", {}).items() if k not in _HIDDEN_TOOL_ARGS
    }
    if published_periods:
        # Giới hạn mã học kỳ / năm học vào các giá trị đã công bố để model không tự đoán mã.
        for field_name in ("semester_code", "academic_year"):
            if field_name in properties:
                values = list(dict.fromkeys(str(p[field_name]) for p in published_periods))
                properties[field_name] = {**properties[field_name], "enum": values}
    return {
        "type": "object",
        "properties": properties,
        "required": [r for r in schema.get("required", []) if r in properties],
        "additionalProperties": False,
    }


def build_authorized_tool_schemas(
    auth: AIAuthContext, *, published_periods: list[dict[str, Any]] | None = None
) -> list[dict[str, Any]]:
    """Chỉ xuất OpenAI-compatible tool schemas cho đúng các tool trong `auth.allowed_tools`.

    `published_periods`: các học kỳ đã công bố (đã lọc theo quyền) để ràng buộc tham số học kỳ.
    """
    schemas: list[dict[str, Any]] = []
    for tool_name in auth.allowed_tools:
        spec = TOOL_REGISTRY.get(tool_name)
        if spec is None:
            continue
        schemas.append(
            {
                "type": "function",
                "function": {
                    "name": spec.tool_name,
                    "description": spec.description,
                    "parameters": _tool_parameters(spec.tool_name, published_periods),
                },
            }
        )
    return schemas

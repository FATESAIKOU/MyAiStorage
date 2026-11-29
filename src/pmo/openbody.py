"""Pure sidecar request builder."""
import re


def is_valid_issue(issue: object) -> bool:
    return isinstance(issue, str) and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#[1-9][0-9]*", issue) is not None


def build_open_body(mode: str, **fields: object) -> dict[str, object]:
    if mode not in ("legacy", "n13a"):
        raise ValueError("invalid role_resolve_mode")
    body = dict(fields)
    if "role" in body:
        if mode == "legacy":
            raise ValueError("role requires n13a")
        for key in ("agent", "provider", "subscription", "model"):
            if key in body:
                raise ValueError(f"role cannot include {key}")
        for key, allowed in (("role", ("impl", "rev", "qa", "arch")), ("data", ("public", "real")), ("task_length", ("short", "long"))):
            if body.get(key) not in allowed:
                raise ValueError(f"invalid {key}")
    else:
        if not isinstance(body.get("agent"), str) or not body["agent"]:
            raise ValueError("missing agent")
    if ("role" in body or "issue" in body) and not is_valid_issue(body.get("issue")):
        raise ValueError("invalid issue")
    # TODO(MLP#1944 ①b)：格式等 Gateway 釘死再改
    if "exclude_family" in body:
        families = body["exclude_family"]
        if not isinstance(families, list) or any(not isinstance(x, str) or not re.fullmatch(r"[a-z0-9_-]+", x) for x in families):
            raise ValueError("invalid exclude_family")
    # TODO(MLP#1944 ①b)：格式等 Gateway 釘死再改
    if "supersedes" in body and (not isinstance(body["supersedes"], str) or not body["supersedes"]):
        raise ValueError("invalid supersedes")
    if "supersede_reason" in body and ("supersedes" not in body or not isinstance(body["supersede_reason"], str) or not body["supersede_reason"]):
        raise ValueError("invalid supersede_reason")
    return body

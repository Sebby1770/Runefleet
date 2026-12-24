"""Shared credential pattern for Studio redactions and offline package validation."""

import re

SECRET = re.compile(
    r"(?ix)\b(?:"
    r"(?:api[_-]?key|password|secret|access[_-]?token|authorization)"
    r"""['"]?\s*[:=]\s*(?:"(?:\\.|[^"\\])*(?:"|$)|'(?:\\.|[^'\\])*(?:'|$)|"""
    r"""(?:bearer|basic)\s+[^\s,'"}]+|[^\s,'"}]+)"""
    r"""|(?:bearer|basic)\s+[^\s,'"}]+|(?:sk-|ghp_|github_pat_)[\w-]{8,})"""
)

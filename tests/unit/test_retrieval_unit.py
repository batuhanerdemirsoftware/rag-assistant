from __future__ import annotations

from ragassist.retrieval import Candidate, fuse, tsquery_terms


def test_tsquery_terms_only_alphanumerics() -> None:
    assert tsquery_terms("What's the VPN's 2FA set-up? ') | !x & y:*") == ("vpn | 2fa | set")
    assert tsquery_terms("What is it?") == ""


def test_reciprocal_rank_fusion() -> None:
    assert fuse([1, 2, 3], [3, 4]) == [3, 1, 2, 4]
    assert fuse([], []) == []


def test_candidate_label() -> None:
    c = Candidate(1, 1, "Handbook", "h.pdf", "3.1 Leave", 4, "t", 1.0)
    assert c.label == "Handbook › 3.1 Leave (p. 4)"
    assert Candidate(1, 1, "FAQ", "f.md", "", None, "t", 1.0).label == "FAQ"
    repeated = Candidate(1, 1, "FAQ", "f.md", "FAQ > Network > VPN", None, "t", 1.0)
    assert repeated.label == "FAQ › Network > VPN"
    assert Candidate(1, 1, "FAQ", "f.md", "FAQ", None, "t", 1.0).label == "FAQ"

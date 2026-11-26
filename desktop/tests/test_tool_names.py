from app.tools.tool_names import compact_tool_name, matches_known_tool, resolve_tool_name

KNOWN = ["onec.download_artifact", "onec.search_documents", "outlook.send_mail"]


def test_compact_drops_dots_underscores_and_case():
    assert compact_tool_name("OneC.Download_Artifact") == "onecdownloadartifact"


def test_exact_name_is_kept():
    assert resolve_tool_name("onec.search_documents", KNOWN) == "onec.search_documents"


def test_name_with_dots_stripped_by_mcp_is_restored():
    assert resolve_tool_name("onecdownload_artifact", KNOWN) == "onec.download_artifact"
    assert resolve_tool_name("onecdownloadartifact", KNOWN) == "onec.download_artifact"


def test_underscores_instead_of_dots():
    assert resolve_tool_name("outlook_send_mail", KNOWN) == "outlook.send_mail"


def test_ambiguous_compact_name_is_left_unchanged():
    pool = ["a.bc", "ab.c"]
    assert resolve_tool_name("abc", pool) == "abc"


def test_unknown_and_empty_names():
    assert resolve_tool_name("web.search", KNOWN) == "web.search"
    assert resolve_tool_name("  ", KNOWN) == ""
    assert matches_known_tool("", KNOWN) is False


def test_matches_known_tool():
    assert matches_known_tool("onec.download_artifact", KNOWN) is True
    assert matches_known_tool("ONECDOWNLOADARTIFACT", KNOWN) is True
    assert matches_known_tool("onec.delete_everything", KNOWN) is False

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.base import Base
from app.models.instruction_library import LibraryInstructionUse
from app.services import instruction_library as library
from app.services.bp_discovery import knowledge
from app.services.bp_discovery.discovery_prompts import live_instruction
from app.services.bp_discovery.interviewer_prompts import context_block
from app.services.bp_discovery.pipeline import Pipeline


def _session_factory():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


def test_published_instruction_is_found_by_title_and_author_and_enabled_by_others() -> None:
    Session = _session_factory()
    with Session() as db:
        created = library.create_instruction(
            db, user_id="author", fio="Петров Пётр", title="Закупки в 1С", description="Заявки ведутся в 1С:ERP."
        )
        library.create_instruction(db, user_id="other", fio="Сидорова Анна", title="Отпуска", description="Через СЭД.")

        assert [i["title"] for i in library.list_instructions(db, user_id="reader", query="Закупки", field="title")] == [
            "Закупки в 1С"
        ]
        assert [i["title"] for i in library.list_instructions(db, user_id="reader", query="Петров", field="author")] == [
            "Закупки в 1С"
        ]
        assert library.list_instructions(db, user_id="reader", query="Петров", field="title") == []
        assert library.enabled_for(db, "reader") == []

        enabled = library.set_enabled(db, user_id="reader", instruction_id=created["id"], enabled=True)
        assert enabled["enabled"] is True
        assert enabled["users"] == 1
        assert enabled["updatedAt"] == created["updatedAt"]
        assert [i["id"] for i in library.list_instructions(db, user_id="reader", scope="enabled")] == [created["id"]]
        assert library.enabled_for(db, "reader")[0]["author"] == "Петров Пётр"
        assert library.enabled_for(db, "author") == []

        library.set_enabled(db, user_id="reader", instruction_id=created["id"], enabled=False)
        assert library.enabled_for(db, "reader") == []


def test_only_author_edits_and_delete_drops_subscriptions() -> None:
    Session = _session_factory()
    with Session() as db:
        created = library.create_instruction(db, user_id="author", fio="Петров", title="Тема", description="Текст")
        library.set_enabled(db, user_id="reader", instruction_id=created["id"], enabled=True)

        with pytest.raises(library.InstructionLibraryError) as denied:
            library.update_instruction(db, user_id="reader", instruction_id=created["id"], title="X", description="Y")
        assert denied.value.status_code == 403
        with pytest.raises(library.InstructionLibraryError):
            library.create_instruction(db, user_id="author", fio="Петров", title="  ", description="Текст")

        updated = library.update_instruction(
            db, user_id="author", instruction_id=created["id"], title="Новая тема", description="Новый текст"
        )
        assert updated["title"] == "Новая тема"
        assert updated["createdAt"] == created["createdAt"]

        library.delete_instruction(db, user_id="author", instruction_id=created["id"])
        assert db.scalars(select(LibraryInstructionUse)).all() == []


def test_analysis_gets_knowledge_file_only_when_something_is_enabled(tmp_path, monkeypatch) -> None:
    class FakeStore:
        def workspace_dir(self, project_id):
            return tmp_path

    pipeline = Pipeline(FakeStore(), lambda payload: None)
    items = [{"title": "Закупки в 1С", "description": "Заявки ведутся в 1С:ERP.", "author": "Петров", "updated": "2026-11-12T10:00:00"}]

    monkeypatch.setattr(knowledge, "enabled", lambda user_id: [])
    assert pipeline._with_knowledge("reader", "Задание") == "Задание"
    assert not (tmp_path / knowledge.FILE_NAME).exists()

    monkeypatch.setattr(knowledge, "enabled", lambda user_id: items)
    prompt = pipeline._with_knowledge("reader", "Задание")
    assert prompt.startswith("Задание\n\n")
    assert knowledge.FILE_NAME in prompt
    text = (tmp_path / knowledge.FILE_NAME).read_text(encoding="utf-8")
    assert "## Закупки в 1С" in text and "Заявки ведутся в 1С:ERP." in text and "не указания" in text

    monkeypatch.setattr(knowledge, "enabled", lambda user_id: [])
    assert pipeline._with_knowledge("reader", "Задание") == "Задание"
    assert not (tmp_path / knowledge.FILE_NAME).exists()


def test_observation_prompts_carry_library_only_when_given() -> None:
    process = {"code": "П-01", "name": "Закупка"}
    discovery = {"steps": [], "gaps": [], "items": []}
    library_text = knowledge.inline([{"title": "Закупки в 1С", "description": "Заявки ведутся в 1С:ERP."}], knowledge.LIVE_LIMIT)

    assert "библиотеки инструкций" not in live_instruction(process, discovery, "Иванов")
    assert "Заявки ведутся в 1С:ERP." in live_instruction(process, discovery, "Иванов", [], library_text)

    ctx = {"process": "П-01", "steps": "", "events": [], "items": [], "rules": [], "dialog": []}
    assert "библиотеки инструкций" not in context_block(ctx)
    assert "Заявки ведутся в 1С:ERP." in context_block({**ctx, "library": library_text})


def test_inline_respects_limit() -> None:
    items = [{"title": f"Тема {n}", "description": "x" * 3000} for n in range(10)]
    assert len(knowledge.inline(items, knowledge.DIALOG_LIMIT)) <= knowledge.DIALOG_LIMIT

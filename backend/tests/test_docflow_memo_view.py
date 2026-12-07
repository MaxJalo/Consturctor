from app.services.docflow_memo_view import layout_id, memo_ref_buckets, present_memo
from app.services.docflow_memos import _history_target_id

PERSON = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
ORDER = "cccccccc-cccc-cccc-cccc-cccccccccccc"
NOMENCLATURE = "dddddddd-dddd-dddd-dddd-dddddddddddd"


def test_layout_matches_predefined_name_and_title() -> None:
    assert layout_id("", "ОрганизацияСовещаний") == "meeting"
    assert layout_id("Организация совещаний (регл.)") == "meeting"
    assert layout_id("Изменение цен комплектующих (продукции) (регл.)") == "prices"
    assert layout_id("Иное") == "plain"
    assert layout_id("Акт служебного расследования (регл.)", "АктСлужебногоРасследования") == "plain"


def test_plain_memo_hides_default_zeros_and_keeps_header() -> None:
    view = present_memo(
        {
            "Организация": {"Description": "НП"},
            "Ответственный": {"Description": "Иванова Анна"},
            "Направление": "ДиректорГлавныйКонструктор",
            "УТО_Лот": "0",
            "УТО_РезультатТендера": "0",
            "КоличествоДокументовИтого": "0",
            "ТекстСлужебнойЗаписки": "Прошу согласовать",
        },
        {},
        description="Иное",
    )
    assert view["layout"] == "plain"
    assert view["tables"] == []
    labels = [field["label"] for section in view["sections"] for field in section["fields"]]
    assert labels == ["Организация", "От кого", "Кому"]
    assert view["sections"][0]["fields"][2]["value"] == "Директор — главный конструктор"


def test_meeting_shows_plan_and_participants() -> None:
    view = present_memo(
        {
            "ТемаСовещания": "План на неделю",
            "ЖелаемаяДатаПроведенияСовещания": "2026-11-20T00:00:00",
            "МестоПроведенияСовещания": "Переговорная 3",
            "МестоПроведенияСовещания_Type": "Edm.String",
            "ВидСовещания": "Внеплановое",
            "СписокУчастников": [
                {"Участник_Key": PERSON, "РольНаСовещании": "Секретарь"},
                {"Участник_Key": "00000000-0000-0000-0000-000000000000"},
            ],
            "ПланСовещания": [{"Пункт": "1", "Задача": "Срок поставки", "Детализация": "", "Комментарий": ""}],
            "УТО_Лот": "0",
        },
        {PERSON: "Петров Пётр"},
        description="Организация совещаний (регл.)",
    )
    assert view["layout"] == "meeting"
    assert view["sections"][0]["title"] == "Совещание"
    date = next(field for field in view["sections"][0]["fields"] if field["key"] == "ЖелаемаяДатаПроведенияСовещания")
    assert date["value"] == "20.11.2026"
    tables = {table["key"]: table for table in view["tables"]}
    assert tables["СписокУчастников"]["rows"] == [["Петров Пётр", "Секретарь"]]
    assert tables["ПланСовещания"]["columns"] == [
        {"key": "Пункт", "label": "Пункт"},
        {"key": "Задача", "label": "Задача"},
    ]
    assert tables["ПланСовещания"]["rows"] == [["1", "Срок поставки"]]


def test_price_table_formats_money_and_names_basis() -> None:
    view = present_memo(
        {
            "ИзменениеЦенСогласованоСФинДиректором": True,
            "ПринятоРешениеПоИзменениюЦен": False,
            "ДокументОснование": ORDER,
            "ДокументОснование_Type": "StandardODATA.Document_ЗаказПоставщику",
            "НоменклатураДляИзмененияЦен": [
                {
                    "Номенклатура_Key": NOMENCLATURE,
                    "ДействующаяЦена": 1000,
                    "НоваяЦена": 1250.5,
                    "ОтклонениеПоЦене": 0,
                    "Лимит": "0",
                }
            ],
        },
        {ORDER: "№ 000045", NOMENCLATURE: "Болт М8"},
        predefined="ИзменениеЦенКомплектующих",
    )
    assert view["layout"] == "prices"
    flags = {field["label"]: field["value"] for field in view["sections"][0]["fields"]}
    assert flags["Согласовано с фин. директором"] == "Да"
    assert flags["Решение принято"] == "Нет"
    basis = next(field for field in view["sections"][1]["fields"] if field["key"] == "ДокументОснование")
    assert basis["value"] == "Заказ поставщику № 000045"
    table = view["tables"][0]
    assert [column["label"] for column in table["columns"]] == ["Номенклатура", "Действующая", "Новая"]
    assert table["rows"] == [["Болт М8", "1 000", "1 250,50"]]


def test_archive_and_gph_and_refs() -> None:
    issue = present_memo(
        {
            "ДатаВозврата": "2026-12-01T00:00:00",
            "ОснованиеДляПолученияДокументаВоВременноеПользование": "Проверка",
            "ВыдачаДокументовИзАрхива": [
                {"АрхивныйДокумент": {"Description": "Договор № 5"}, "КоличествоЛистов": 3}
            ],
        },
        {},
        predefined="ВыдачаДокументовИзАрхива",
    )
    assert issue["sections"][0]["fields"][0]["value"] == "01.12.2026"
    assert issue["tables"][0]["rows"] == [["Договор № 5", "3"]]

    gph = present_memo({"ТиповойДоговор": False, "СуммаДоговораГПХ": 0}, {}, predefined="ЗаключениеДоговораГПХ")
    assert gph["sections"][0]["fields"] == [
        {"key": "ТиповойДоговор", "label": "Типовой договор", "value": "Нет", "type": "text"}
    ]

    buckets = memo_ref_buckets(
        {"СписокУчастников": [{"Участник_Key": PERSON}], "Ответственный": {"Description": "Уже есть"}},
        predefined="ОрганизацияСовещаний",
    )
    assert buckets == {"Catalog_ФизическиеЛица": {PERSON}}


def test_memo_route_uses_docflow_target_when_history_has_one() -> None:
    target = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    assert _history_target_id([{"target_id": ""}, {"target_id": target}]) == target
    assert _history_target_id([{"id": "task"}]) == ""

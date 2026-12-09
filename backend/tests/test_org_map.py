from app.schemas.auth import UserDirectoryItem
from app.services.auth_service import org_map_from_directory


def test_directory_becomes_sed_org_map() -> None:
    body = org_map_from_directory(
        [
            UserDirectoryItem(
                id="u1",
                fio="Анна Де Армас",
                department="Тест",
                position="Администратор документооборота",
            )
        ]
    )
    assert body.units[0].id == "Тест"
    assert body.units[0].name == "Тест"
    assert body.units[0].parent_id == ""
    assert body.members[0].user_id == "u1"
    assert body.members[0].fio == "Анна Де Армас"
    assert body.members[0].unit_id == "Тест"

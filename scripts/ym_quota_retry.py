"""List stopped parts of the configured YM business or resume one by identifier."""

import argparse
import json

from app.utils.marketplace_credentials import snapshot
from app.utils.ym_dispatch import retry_stopped

from common.ym_quota import db_path, transaction


def main() -> None:
    parser = argparse.ArgumentParser(description="Остановленные загрузки Яндекс Маркета")
    parser.add_argument("--resume", help="Идентификатор задания из списка")
    args = parser.parse_args()
    if not db_path().exists():
        return
    connection = snapshot()["ym"]
    if not connection.available:
        parser.error("Кабинет недоступен")
    business = connection.value("YM_BUSINESS_ID")
    org = connection.organization_id or "default"
    if args.resume:
        try:
            sent = retry_stopped(args.resume, business, org)
        except ValueError as exc:
            parser.error(str(exc))
        print("В очереди" if sent else "Постановка не подтверждена, ожидается восстановление")
        return
    with transaction() as db:
        for row in db.execute(
            "SELECT id,task,args FROM outbox WHERE business=? AND org=? AND failures>=7",
            (business, org),
        ):
            params = json.loads(row["args"])
            print(
                row["id"],
                row["task"],
                params.get("date_from") or params.get("year"),
                params.get("date_to") or params.get("month"),
            )


if __name__ == "__main__":
    main()

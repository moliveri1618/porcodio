# Defines API routes and endpoints related to progetti


from pprint import pformat, pformat, pprint

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    HTTPException,
    Response,
    status,
)
import sys
import os
from sqlmodel import Session, select
from sqlalchemy.orm import selectinload, joinedload, load_only
from sqlalchemy import delete, and_, case, func, update
from math import ceil
from typing import Optional, List
from datetime import date

# from pprint import pprint


if os.getenv("GITHUB_ACTIONS"):
    sys.path.append(os.path.dirname(__file__))
from routers.progetti_parsing import parse_contratto_text_v2
from models.progetti import Progetti, ExportExcelRequest, ProgettoSelezionatoExport
from models.clienti import Cliente
from models.fornitori import Fornitore
from models.scheda_tecnica_pezzo import SchedaTecnicaPezzo
from models.dati_cantiere import DatiCantiere
from datetime import datetime, timedelta
from models.progetto_fornitore_link import ProgettoFornitoreLink
from schemas.progetti import ProgettiCreate, ProgettiRead, ProgettiUpdate, ProgettoSplitRequest
from routers.utils import *
from routers.utils_parsing import (
    parse_contratto_text,
    pdf_to_text_from_bytes,
    save_schede_tecniche_logic_gesty,
    create_dati_cantiere,
)
from dependecies import get_db
from sqlalchemy import nulls_last
from io import BytesIO
from openpyxl import Workbook
from fastapi.responses import StreamingResponse
from sqlalchemy import text
from openpyxl.worksheet.table import Table, TableStyleInfo
from openpyxl.utils import get_column_letter
from openpyxl.styles import Font, PatternFill
from sqlalchemy import or_, cast, DateTime, String
from datetime import datetime

router = APIRouter()


def get_valid_supplier_links(progetto: Progetti):
    return [link for link in (progetto.fornitori_links or []) if link.fornitore_id != 2]


def _fornitore_exists(db: Session, fornitore_id: int) -> bool:
    if not fornitore_id or fornitore_id == 0:
        return False
    return (
        db.exec(select(Fornitore.id).where(Fornitore.id == fornitore_id)).first()
        is not None
    )


def has_any_file(arr):
    return bool(arr) and any((x.file_name or "").strip() for x in arr)


def has_any_file_V2(arr):
    if not arr:
        return False

    for x in arr:
        if isinstance(x, dict):
            if str(x.get("file_name") or "").strip():
                return True
        else:
            if str(getattr(x, "file_name", "") or "").strip():
                return True

    return False


def _link_importo(f, previous: dict):
    """importo from the payload; if the frontend did not send it, keep the saved one."""
    if "importo" in getattr(f, "model_fields_set", ()):
        return f.importo
    return previous.get(int(f.fornitore_id))


def _replace_fornitori_links(db: Session, progetto_pk: int, fornitori_payload: list):

    previous_importi = dict(
        db.exec(
            select(ProgettoFornitoreLink.fornitore_id, ProgettoFornitoreLink.importo).where(
                ProgettoFornitoreLink.progetto_id == progetto_pk
            )
        ).all()
    )

    # delete existing links
    db.query(ProgettoFornitoreLink).filter(
        ProgettoFornitoreLink.progetto_id == progetto_pk
    ).delete(synchronize_session=False)

    # insert new links
    # dati cantiere , id=2, must always be present
    fornitori_payload = list(fornitori_payload or [])

    if not any(int(f.fornitore_id) == 2 for f in fornitori_payload):
        fornitori_payload.insert(
            0,
            type(
                "Tmp",
                (),
                {
                    "fornitore_id": 2,
                    "contratti": [],
                    "rilievi_misure": [],
                    "prodotti_fornitore": [],
                },
            )(),
        )

    # Prevent duplicate supplier links
    seen_ids = set()

    for f in fornitori_payload:
        fornitore_id = int(f.fornitore_id)

        if fornitore_id in seen_ids:
            continue

        if not _fornitore_exists(db, fornitore_id):
            continue

        seen_ids.add(fornitore_id)

        link = ProgettoFornitoreLink(
            progetto_id=progetto_pk,
            fornitore_id=fornitore_id,
            contratti=([c.model_dump() for c in f.contratti] if f.contratti else []),
            rilievi_misure=(
                [r.model_dump() for r in f.rilievi_misure] if f.rilievi_misure else []
            ),
            prodotti_fornitore=(
                [p.model_dump() for p in f.prodotti_fornitore]
                if f.prodotti_fornitore
                else []
            ),
            importo=_link_importo(f, previous_importi),
        )

        db.add(link)


def create_or_update_progetto(progetto: ProgettiCreate, db: Session) -> Progetti:
    """
    Upsert by progetto.progetto_id:
      - If progetto_id is present and matches an existing row -> UPDATE that row.
      - Else -> CREATE a new Progetti row.
    Also (re)syncs ProgettoFornitoreLink entries for this progetto.
    """

    existing = None
    if progetto.progetto_id:
        existing = db.exec(
            select(Progetti).where(Progetti.progetto_id == progetto.progetto_id)
        ).first()

    # # Skip existing projects, EXCEPT 10842
    # if existing and str(progetto.progetto_id) != "10842":
    #     return None

    # Skip existing projects
    if existing:
        return None

    # --- CREATE path ---
    db_progetto = Progetti(
        progetto_id=progetto.progetto_id,
        tecnico=progetto.tecnico,
        azienda=progetto.azienda,
        centro_di_costo=progetto.centro_di_costo,
        stato=progetto.stato,
        commerciale=progetto.commerciale,
        cliente_id=progetto.cliente_id,
        data_creazione=progetto.data_creazione,
        data_cambiamento_stato=progetto.data_cambiamento_stato,
        data_primo_pagamento=progetto.data_primo_pagamento,
        importo=progetto.importo,
        importo_parz=progetto.importo_parz,
        upload_id=progetto.upload_id,
        upload_id_progetto_files=progetto.upload_id_progetto_files,
        contratti_extra=progetto.contratti_extra,
        status_percent=25,
        taglia_progetto=None,
        new_api=bool(progetto.new_api),
    )
    db.add(db_progetto)
    db.commit()
    db.refresh(db_progetto)

    # db.add(default_link)
    _replace_fornitori_links(db, db_progetto.id, progetto.fornitori)

    db.commit()
    db_progetto = db.exec(
        select(Progetti)
        .where(Progetti.id == db_progetto.id)
        .options(
            joinedload(Progetti.cliente),
            selectinload(Progetti.fornitori_links),
        )
    ).first()

    pointing = calculate_project_point_db(db_progetto)
    db_progetto.taglia_progetto = pointing["point_taglia"]

    db.add(db_progetto)
    db.commit()
    db.refresh(db_progetto)

    return db_progetto


def compute_status_percent_db(progetto: Progetti) -> int:

    # exclude dati cantiere (id=2)
    links = get_valid_supplier_links(progetto)
    n = len(links)

    rilievo_done = 1 if (progetto.upload_id or "").strip() else 0
    contratto_done = 1 if (progetto.upload_id_progetto_files or "").strip() else 0
    project_part = (rilievo_done + contratto_done) * 12.5

    if n == 0:
        return 25

    contratti_per_link = 50 / n
    rilievi_per_link = 25 / n
    total = project_part

    for link in links:
        if link.contratti:
            total += contratti_per_link
        if link.rilievi_misure:
            total += rilievi_per_link

    return max(0, min(100, round(total)))


def compute_status_percent(progetto: ProgettiCreate) -> int:

    # exclude dati cantiere (id=2)
    fornitori = [f for f in (progetto.fornitori or []) if f.fornitore_id != 2]

    n = len(fornitori)

    # Project-level = 25 total
    rilievo_done = 1 if (progetto.upload_id or "").strip() else 0
    contratto_done = 1 if (progetto.upload_id_progetto_files or "").strip() else 0
    project_part = (rilievo_done + contratto_done) * 12.5

    if n == 0:
        return max(0, min(100, round(project_part)))

    # Supplier-level
    contratti_per_link = 50 / n
    rilievi_per_link = 25 / n

    total = project_part

    for f in fornitori:
        if has_any_file(f.contratti):
            total += contratti_per_link
        if has_any_file(f.rilievi_misure):
            total += rilievi_per_link

    return max(0, min(100, round(total)))


def compute_status_percent_db_edit(progetto: Progetti) -> int:

    # exclude dati cantiere (id=2)
    links = get_valid_supplier_links(progetto)
    n = len(links)

    # Project-level = 25 total
    rilievo_done = 1 if (progetto.upload_id or "").strip() else 0
    contratto_done = 1 if (progetto.upload_id_progetto_files or "").strip() else 0
    project_part = (rilievo_done + contratto_done) * 12.5

    if n == 0:
        return max(0, min(100, round(project_part)))

    # Supplier-level
    contratti_per_link = 50 / n
    rilievi_per_link = 25 / n

    total = project_part

    for link in links:
        if has_any_file_V2(link.contratti):
            total += contratti_per_link

        if has_any_file_V2(link.rilievi_misure):
            total += rilievi_per_link

    return max(0, min(100, round(total)))


def format_it(number: float) -> str:
    return f"{number:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

def build_prodotti_from_parsed_fornitori(parsed_fornitori):
    prodotti_by_fornitore = {}

    for item in parsed_fornitori:
        fornitore_id = item.get("fornitore_id")
        design = item.get("Design")
        quantita = item.get("Quantita", 1)

        if not fornitore_id or not design:
            continue

        prodotti_by_fornitore.setdefault(fornitore_id, []).append(
            {
                "nome": design,
                "quantita": int(quantita),
            }
        )

    return prodotti_by_fornitore


@router.post("/calc-taglia-existing-projects")
def get_projects_pointing(db: Session = Depends(get_db)):
    stmt = (
        select(Progetti)
        .options(
            selectinload(Progetti.fornitori_links),
            joinedload(Progetti.cliente),
        )
        .order_by(Progetti.id.asc())
    )

    progetti = db.exec(stmt).all()

    result = {}

    for p in progetti:
        point_taglia = calculate_project_point_db(p)["point_taglia"]

        # save into DB
        p.taglia_progetto = point_taglia
        db.add(p)

        result[p.id] = {
            "point_taglia": point_taglia,
            "importo_parz": p.importo_parz,
        }

    db.commit()

    return result


# Create
@router.post("", response_model=ProgettiRead)
def create_progetto(progetto: ProgettiCreate, db: Session = Depends(get_db)):

    # --- compute importo_parz server-side ---
    cdc = (progetto.centro_di_costo or "").strip().lower()
    aliquota = 0.042 if cdc == "genova" else 0.025
    calc_importo_parz = (progetto.importo or 0.0) * aliquota

    # 1. Create the Progetto record
    data_cambiamento_stato = progetto.data_cambiamento_stato or None
    db_progetto = Progetti(
        progetto_id=progetto.progetto_id,
        tecnico=progetto.tecnico,
        azienda=progetto.azienda,
        centro_di_costo=progetto.centro_di_costo,
        commerciale=progetto.commerciale,
        stato=progetto.stato,
        data_cambiamento_stato=data_cambiamento_stato,
        cliente_id=progetto.cliente_id,
        data_creazione=progetto.data_creazione,
        importo=progetto.importo,
        importo_parz=calc_importo_parz,
        upload_id=progetto.upload_id,
        upload_id_progetto_files=progetto.upload_id_progetto_files,
        contratti_extra=progetto.contratti_extra,
        data_primo_pagamento=progetto.data_primo_pagamento,
        data_rilievo_misure=progetto.data_rilievo_misure,
        status_percent=compute_status_percent(progetto),
    )

    db.add(db_progetto)
    db.commit()
    db.refresh(db_progetto)

    # 2. Create associated ProgettoFornitoreLink entries
    for f in progetto.fornitori:
        link = ProgettoFornitoreLink(
            progetto_id=db_progetto.id,
            fornitore_id=f.fornitore_id,
            contratti=[c.model_dump() for c in f.contratti] if f.contratti else [],
            rilievi_misure=(
                [r.model_dump() for r in f.rilievi_misure] if f.rilievi_misure else []
            ),
            prodotti_fornitore=(
                [p.model_dump() for p in f.prodotti_fornitore]
                if f.prodotti_fornitore
                else []
            ),
            importo=f.importo,
        )
        db.add(link)

    db.commit()
    db_progetto = db.exec(
        select(Progetti)
        .where(Progetti.id == db_progetto.id)
        .options(
            joinedload(Progetti.cliente),
            selectinload(Progetti.fornitori_links),
        )
    ).first()

    pointing = calculate_project_point_db(db_progetto)
    db_progetto.taglia_progetto = pointing["point_taglia"]

    db.add(db_progetto)
    db.commit()
    db.refresh(db_progetto)

    return db_progetto


# Get from gesty
@router.get("/get_progetti_gesty/v2")
async def progetti_from_gesty(db: Session = Depends(get_db)):
    """
    Calls the dip-tecnico API with Bearer token in header
    """

    payload = fetch_from_gesty("dip-tecnico")

    # pprint(payload)

    # # Export payload to txt
    # with open("gesty_payload.txt", "w", encoding="utf-8") as f:
    #     f.write(pformat(payload, width=120))

    current_date = datetime.now()
    ninety_days_ago = current_date - timedelta(days=90)

    payload = [
        project
        for project in payload
        if project.get("Progetto", {}).get("data_primo_pagamento")
        and datetime.strptime(project["Progetto"]["data_primo_pagamento"], "%Y-%m-%d")
        >= ninety_days_ago
        # and str(project.get("Progetto", {}).get("id")) == "10502"
    ]

    payload = attach_file_links(payload)
    clienti_inserted_info = create_clienti_from_payload(db, payload)
    progetti_payload = build_progetti_payloads(payload)

    created = []
    for body in progetti_payload:
        progetto_in = ProgettiCreate(**body)
        saved = create_or_update_progetto(progetto_in, db=db)
        if saved is not None:

            ### parsing logic from here ###

            # get contratto code
            upload_url = body.get("upload_id")
            contratto_code = (
                upload_url.rstrip("/").split("/")[-1]
                if upload_url
                else None
            )

            # Download the contract PDF(s)
            if contratto_code:
                pdf_bytes = await fetch_pdf_from_crm(
                    "contratto",
                    contratto_code,
                )

                # pass pdf_bytes to your parser
                if pdf_bytes:
                    text_content = pdf_to_text_from_bytes(pdf_bytes)
                    parsed_results = parse_contratto_text(
                        text_content, db
                    )

            # Save schede tecniche using the DB project id
            if parsed_results:
                save_schede_tecniche_logic_gesty(
                    progetto_id=saved.id,
                    schede_tecniche=parsed_results.get("SchedeTecniche", {}),
                    db=db,
                )

            # dati cantiere

            # add to res array
            db.refresh(saved)
            created.append(saved.model_dump())

    return {
        "created": created,
        # "payload": payload,
        # "parsed": parsed_results,
    }


# # Get from gesty
@router.get("/get_progetti_gesty/v3")
async def progetti_from_gesty_v3(db: Session = Depends(get_db)):
    """
    Calls the dip-tecnico API with Bearer token in header
    """

    payload = fetch_from_gesty("dip-tecnico")

    # Keep only progetto 10842
    # payload = [
    #     progetto
    #     for progetto in payload
    #     if str(progetto.get("Progetto", {}).get("id")) == "10502"
    # ]
    # pprint(payload)

    # # Export payload to txt
    # with open("gesty_payload.txt", "w", encoding="utf-8") as f:
    #     f.write(pformat(payload, width=120))

    current_date = datetime.now()
    ninety_days_ago = current_date - timedelta(days=90)

    payload = [
        project
        for project in payload
        if project.get("Progetto", {}).get("data_primo_pagamento")
        and datetime.strptime(project["Progetto"]["data_primo_pagamento"], "%Y-%m-%d")
        >= ninety_days_ago
    ]

    payload = attach_file_links(payload)
    clienti_inserted_info = create_clienti_from_payload(db, payload)
    progetti_payload = build_progetti_payloads(payload)

    created = []
    for body in progetti_payload:
        progetto_in = ProgettiCreate(**body)
        saved = create_or_update_progetto(progetto_in, db=db)
        if saved is not None:
            # print('here')

            ### parsing logic from here ###
            parsed_results = None

            # get contratto code
            upload_url = body.get("upload_id")
            contratto_code = (
                upload_url.rstrip("/").split("/")[-1] if upload_url else None
            )

            # Download the contract PDF(s)
            if contratto_code:
                pdf_bytes = await fetch_pdf_from_crm(
                    "contratto",
                    contratto_code,
                )

                # pass pdf_bytes to your parser
                if pdf_bytes:
                    text_content = pdf_to_text_from_bytes(pdf_bytes)
                    parsed_results = parse_contratto_text_v2(text_content, db)

                    # overwrite prodotti_fornitore using PDF data
                    prodotti_by_fornitore = build_prodotti_from_parsed_fornitori(
                        parsed_results.get("Fornitori", [])
                    )

                    links = db.exec(
                        select(ProgettoFornitoreLink).where(
                            ProgettoFornitoreLink.progetto_id == saved.id
                        )
                    ).all()

                    # supplier costs, only when their sum matches IMPONIBILE
                    importi = (parsed_results.get("ImportiFornitori") or {}).get("importi") or {}

                    for link in links:
                        if link.fornitore_id in prodotti_by_fornitore:
                            link.prodotti_fornitore = prodotti_by_fornitore[link.fornitore_id]
                        if link.fornitore_id in importi:
                            link.importo = importi[link.fornitore_id]
                        db.add(link)

                    db.commit()

            # Save schede tecniche using the DB project id
            if parsed_results:

                # print("parsed_results", parsed_results)
                save_schede_tecniche_logic_gesty(
                    progetto_id=saved.id,
                    schede_tecniche=parsed_results.get("SchedeTecniche", {}),
                    db=db,
                )

                # dati cantiere
                create_dati_cantiere(
                    db=db,
                    progetto_id=saved.id,
                    parsed_results=parsed_results
                )

            # add to res array
            db.refresh(saved)
            created.append(saved.model_dump())

    return {
        "created": created,
        # "payload": payload,
        # "parsed": parsed_results,
    }


# Stato of projects still without data_primo_pagamento (same value used by the frontend)
STATO_RILIEVO_IN_CORSO = "RILIEVO IN CORSO"

# Tecnico cleared when a project moves to codifica (gets its first payment date)
TECNICO_CLEARED_IN_CODIFICA = "tigullio design"


def _fornitore_0_to_altro(suppliers: dict, altro_id: int) -> dict:
    """Gesty suppliers with id 0 (no real supplier, e.g. "Servizi accessori") become one ALTRO
    entry; their prodotti are merged (also into an ALTRO already in the list: one link per fornitore)."""
    out = {}
    altro = None
    for name, f in suppliers.items():
        f = f or {}
        if str(f.get("id")) in ("0", str(altro_id)):
            if altro is None:
                altro = {"id": str(altro_id), "prodotti": []}
                out["ALTRO"] = altro
            altro["prodotti"] += f.get("prodotti") or []
        else:
            out[name] = f
    return out


# Get contratti from gesty: stato DO,RM, contratti of the last 90 days.
# Existing projects are skipped before any processing; new ones are created (new_api stays False).
# Suppliers with id 0 are assigned to the ALTRO fornitore (skipped only if ALTRO is not in the DB).
@router.get("/get_progetti_gesty/contratti/v2")
async def progetti_from_gesty_contratti_v2(
    limit: int = Query(20, ge=1, description="Max new projects processed per call"),
    db: Session = Depends(get_db),
):
    """
    Calls the Gesty contratti API filtered by stato_ordine DO,RM and
    data_contratto in the last 90 days, then imports only the new projects
    (at most `limit` per call; call again to process the remaining ones).
    """
    ninety_days_ago = datetime.now().date() - timedelta(days=90)
    payload = fetch_contratti_filtrati_from_gesty(
        stato_ordine="DO,RM",
        data_contratto_da=ninety_days_ago.isoformat(),
    )

    # 1. Check which projects already exist (single query)
    gesty_ids = {
        str((item.get("Progetto") or {}).get("id") or "").strip()
        for item in payload
    }
    gesty_ids.discard("")
    existing_ids = (
        set(
            db.exec(
                select(Progetti.progetto_id).where(Progetti.progetto_id.in_(gesty_ids))
            ).all()
        )
        if gesty_ids
        else set()
    )

    # ALTRO fornitore, used for Gesty suppliers with id 0
    altro_id = db.exec(
        select(Fornitore.id)
        .where(func.upper(func.trim(Fornitore.nome_cliente)) == "ALTRO")
        .order_by(Fornitore.id)
    ).first()

    # 2. Keep only new, importable projects
    new_payload = []
    skipped_existing = []
    skipped_no_id = 0
    skipped_fornitore_0 = []
    fornitore_0_to_altro = []

    for item in payload:
        project = item.get("Progetto") or {}
        project_id = str(project.get("id") or "").strip()

        if not project_id:
            skipped_no_id += 1
            continue
        if project_id in existing_ids:
            skipped_existing.append(project_id)
            continue
        # Supplier ID 0 -> ALTRO (skip the project only if ALTRO is missing)
        suppliers = project.get("fornitori") or {}
        if isinstance(suppliers, dict) and any(
            str((f or {}).get("id")) == "0" for f in suppliers.values()
        ):
            if altro_id is None:
                skipped_fornitore_0.append(project_id)
                continue
            project["fornitori"] = _fornitore_0_to_altro(suppliers, altro_id)
            fornitore_0_to_altro.append(project_id)

        new_payload.append(item)

    # Process at most `limit` new projects per call
    remaining = max(len(new_payload) - limit, 0)
    new_payload = new_payload[:limit]
    processed_ids = {str(i["Progetto"].get("id")).strip() for i in new_payload}
    fornitore_0_to_altro = [p for p in fornitore_0_to_altro if p in processed_ids]

    # 3. Process only the new projects
    new_payload = attach_file_links(new_payload)
    create_clienti_from_payload(db, new_payload)
    progetti_payload = build_progetti_payloads(new_payload)

    # Projects without data_primo_pagamento: data_creazione = import date (today)
    import_date = datetime.combine(datetime.now().date(), datetime.min.time())

    created = []
    created_without_payment_date = []
    for i, body in enumerate(progetti_payload, start=1):
        print(f"[contratti/v2] {i}/{len(progetti_payload)} progetto {body.get('progetto_id')}", flush=True)
        without_payment_date = not body.get("data_creazione")
        if without_payment_date:
            body["data_creazione"] = import_date
            body["data_cambiamento_stato"] = import_date
        # no payment yet -> RILIEVO IN CORSO, otherwise ATTIVO
        body["stato"] = STATO_RILIEVO_IN_CORSO if without_payment_date else "ATTIVO"
        progetto_in = ProgettiCreate(**body)
        saved = create_or_update_progetto(progetto_in, db=db)
        if saved is not None:

            ### parsing logic from here ###
            parsed_results = None

            # get contratto code
            upload_url = body.get("upload_id")
            contratto_code = (
                upload_url.rstrip("/").split("/")[-1] if upload_url else None
            )

            # Download the contract PDF(s)
            if contratto_code:
                pdf_bytes = await fetch_pdf_from_crm(
                    "contratto",
                    contratto_code,
                )

                # pass pdf_bytes to your parser
                if pdf_bytes:
                    text_content = pdf_to_text_from_bytes(pdf_bytes)
                    parsed_results = parse_contratto_text_v2(text_content, db)

                    # overwrite prodotti_fornitore using PDF data
                    prodotti_by_fornitore = build_prodotti_from_parsed_fornitori(
                        parsed_results.get("Fornitori", [])
                    )

                    links = db.exec(
                        select(ProgettoFornitoreLink).where(
                            ProgettoFornitoreLink.progetto_id == saved.id
                        )
                    ).all()

                    # supplier costs, only when their sum matches IMPONIBILE
                    importi = (parsed_results.get("ImportiFornitori") or {}).get("importi") or {}

                    for link in links:
                        if link.fornitore_id in prodotti_by_fornitore:
                            link.prodotti_fornitore = prodotti_by_fornitore[link.fornitore_id]
                        if link.fornitore_id in importi:
                            link.importo = importi[link.fornitore_id]
                        db.add(link)

                    db.commit()

            # Save schede tecniche using the DB project id
            if parsed_results:

                # print("parsed_results", parsed_results)
                save_schede_tecniche_logic_gesty(
                    progetto_id=saved.id,
                    schede_tecniche=parsed_results.get("SchedeTecniche", {}),
                    db=db,
                )

                # dati cantiere
                create_dati_cantiere(
                    db=db,
                    progetto_id=saved.id,
                    parsed_results=parsed_results
                )

            # add to res array
            db.refresh(saved)
            created.append(saved.model_dump())
            if without_payment_date:
                created_without_payment_date.append(saved.progetto_id)

    result = {
        "created": created,
        "total_received": len(payload),
        "total_created": len(created),
        "remaining": remaining,
        "skipped_existing": skipped_existing,
        "skipped_no_id": skipped_no_id,
        "created_without_payment_date": created_without_payment_date,
        "skipped_fornitore_0": skipped_fornitore_0,
        "fornitore_0_to_altro": fornitore_0_to_altro,
    }
    # pprint({k: v for k, v in result.items() if k != "created"})
    return result


# Sync Pagamenti (codifica): fill data_primo_pagamento from Gesty (dip-tecnico + contratti)
# for projects already in the DB (e.g. imported by acquisizione) that have none yet.
# Fast path: 2 Gesty calls + 1 DB read + 1 bulk update. Never creates projects and
# never overwrites an existing payment date.
@router.get("/get_progetti_gesty/v3/aggiorna_pagamento")
def aggiorna_data_primo_pagamento(db: Session = Depends(get_db)):
    """
    Payment dates come from two Gesty sources: dip-tecnico (as get_progetti_gesty/v3) and
    contratti (as contratti/v2: stato DO,RM, contracts of the last 90 days); dip-tecnico wins
    when both have a date. Only payments of the last 90 days are used.
    For every existing project with data_primo_pagamento NULL, set it from Gesty.
    Projects still in RILIEVO IN CORSO move to ATTIVO; any other stato is left untouched.
    Projects with tecnico Tigullio Design get an empty tecnico.
    """
    ninety_days_ago = datetime.now() - timedelta(days=90)

    def _pagamenti(payload) -> dict:
        out = {}
        for item in payload or []:
            prj = item.get("Progetto") or {}
            pid = str(prj.get("id") or "").strip()
            raw = (prj.get("data_primo_pagamento") or "").strip()
            if not pid or not raw:
                continue
            try:
                data = datetime.strptime(raw, "%Y-%m-%d")
            except ValueError:
                continue
            if data >= ninety_days_ago:
                out[pid] = data
        return out

    # contratti is an extra source: if it fails, the sync still runs on dip-tecnico
    contratti_error = None
    try:
        pagamenti = _pagamenti(
            fetch_contratti_filtrati_from_gesty(
                stato_ordine="DO,RM",
                data_contratto_da=ninety_days_ago.date().isoformat(),
            )
        )
    except HTTPException as e:
        contratti_error = str(e.detail)
        pagamenti = {}
    pagamenti.update(_pagamenti(fetch_from_gesty("dip-tecnico")))

    if not pagamenti:
        return {"total_checked": 0, "total_updated": 0, "updated": [], "contratti_error": contratti_error}

    progetti = db.exec(
        select(Progetti.id, Progetti.progetto_id, Progetti.stato, Progetti.tecnico).where(
            Progetti.progetto_id.in_(list(pagamenti)),
            Progetti.data_primo_pagamento.is_(None),
        )
    ).all()

    updates = []
    updated = []
    for db_id, progetto_id, stato, tecnico in progetti:
        row = {"id": db_id, "data_primo_pagamento": pagamenti[progetto_id]}
        if (stato or "").strip().upper() == STATO_RILIEVO_IN_CORSO:
            row["stato"] = "ATTIVO"
        if (tecnico or "").strip().lower() == TECNICO_CLEARED_IN_CODIFICA:
            row["tecnico"] = ""
        updates.append(row)
        updated.append({
            "progetto_id": progetto_id,
            "new": row["data_primo_pagamento"].date().isoformat(),
            "stato": row.get("stato", stato),
            "tecnico": row.get("tecnico", tecnico),
        })

    if updates:
        db.execute(update(Progetti), updates)  # bulk UPDATE by primary key
        db.commit()

    return {
        "total_checked": len(pagamenti),
        "total_updated": len(updates),
        "updated": updated,
        "contratti_error": contratti_error,
    }


# Get all
@router.get("")
def read_progetti(db: Session = Depends(get_db)):
    # start_time = time.perf_counter()

    # Eager load cliente and links with their fornitori in one go
    stmt = (
        select(Progetti)
        .options(
            selectinload(Progetti.cliente),
            selectinload(Progetti.fornitori_links).selectinload(
                ProgettoFornitoreLink.fornitore
            ),
        )
        .order_by(nulls_last(Progetti.data_creazione.desc()))
        # .limit(25)
    )
    progetti = db.exec(stmt).all()

    if not progetti:
        raise HTTPException(status_code=404, detail="No progetti found")

    result = []
    for progetto in progetti:
        cliente = progetto.cliente
        cliente_dict = (
            {
                "id": cliente.id,
                "nome_cliente": cliente.nome_cliente,
                "citta": cliente.citta,
                "indirizzo": cliente.indirizzo,
                "numero_tel": cliente.numero_tel,
                "centro_di_costo": cliente.centro_di_costo,
                "contatti": cliente.contatti,
                "note": cliente.note,
                "data_creazione_cliente": cliente.data_creazione,
            }
            if cliente
            else {}
        )

        fornitori_list = []
        for link in progetto.fornitori_links:
            fornitore = link.fornitore
            if fornitore:
                fornitori_list.append(
                    {
                        "id": fornitore.id,
                        "nome_fornitore": fornitore.nome_cliente,
                        "indirizzo": fornitore.indirizzo,
                        "citta": fornitore.citta,
                        "numero_tel": fornitore.numero_tel,
                        "sito": fornitore.sito,
                        "contatti": fornitore.contatti,
                        "data_creazione_fornitore": fornitore.data_creazione,
                        "contratti": link.contratti,
                        "rilievi_misure": link.rilievi_misure,
                        "prodotti_fornitore": link.prodotti_fornitore,
                        "note": link.note,
                    }
                )

        result.append(
            {
                "id": progetto.id,
                "upload_id": progetto.upload_id,
                "upload_id_progetto_files": progetto.upload_id_progetto_files,
                "contratti_extra": progetto.contratti_extra,
                "tecnico": progetto.tecnico,
                "stato": progetto.stato,
                "commerciale": progetto.commerciale,
                "azienda": progetto.azienda,
                "note": progetto.note,
                "centro_di_costo": progetto.centro_di_costo,
                "cliente_id": progetto.cliente_id,
                "data_cambiamento_stato": progetto.data_cambiamento_stato,
                "data_creazione": progetto.data_creazione,
                "importo": progetto.importo,
                "importo_parz": progetto.importo_parz,
                "cliente": cliente_dict,
                "fornitori": fornitori_list,
            }
        )

    # elapsed = time.perf_counter() - start_time
    return result


@router.get("/sum-importo-parz")
def sum_importo_parz(
    n: int = Query(..., ge=1),
    db: Session = Depends(get_db),
):
    rows = db.exec(
        select(Progetti.importo_parz)
        .where(func.upper(func.coalesce(Progetti.stato, "")) != "INVIATO")
        .order_by(Progetti.id.asc())
        .limit(n)
    ).all()

    total = sum(x or 0 for x in rows)

    return {
        "n": n,
        "sum_importo_parz": total,
    }


@router.get("/sum-importo-mensile-filtrato")
def sum_importo_filtrato(
    tipo_importo: str = Query("totale", pattern="^(totale|parziale)$"),
    stato: Optional[str] = Query(None),
    data_da: Optional[str] = Query(None),
    data_a: Optional[str] = Query(None),
    tecnico: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    colonna_importo = (
        Progetti.importo_parz
        if tipo_importo.lower() == "parziale"
        else Progetti.importo
    )

    query = select(func.coalesce(func.sum(colonna_importo), 0))
    conditions = []

    # tecnico
    if tecnico and tecnico.strip() and tecnico.lower() != "generali":
        conditions.append(Progetti.tecnico == tecnico.strip())

    # stato
    if stato and stato.strip():
        stato_clean = stato.strip().upper()

        # TUTTI means "all statuses" -> don't filter by stato
        if stato_clean != "TUTTI":
            conditions.append(Progetti.stato == stato_clean)

    # date
    if data_da:
        conditions.append(Progetti.data_cambiamento_stato >= f"{data_da}T00:00:00.000Z")

    if data_a:
        conditions.append(Progetti.data_cambiamento_stato <= f"{data_a}T23:59:59.999Z")

    query = query.where(*conditions)

    totale = db.exec(query).first()
    return totale


# @router.post("/export-excel-importo-mensile")
# def export_progetti_excel(payload: ExportExcelRequest):

#     projects = payload.projects

#     wb = Workbook()
#     ws = wb.active
#     ws.title = "Progetti"

#     headers = [
#         "Committente",
#         "Tecnico",
#         "Commerciale",
#         "Città",
#         "Azienda",
#         "Stato",
#         "Data",
#         "Importo",
#         "Importo Parziale",
#     ]
#     ws.append(headers)

#     totale_importo = 0
#     totale_importo_parz = 0

#     for progetto in projects:

#         totale_importo += progetto.importo or 0
#         totale_importo_parz += progetto.importo_parz or 0

#         cliente_nome = (
#             progetto.cliente.nome_cliente
#             if progetto.cliente
#             else progetto.nome_cliente
#         )

#         tecnico = (
#             progetto.tecnico
#             or (
#                 progetto.cliente.tecnico
#                 if progetto.cliente
#                 else None
#             )
#         )

#         ws.append(
#             [
#                 cliente_nome,
#                 tecnico,
#                 progetto.commerciale,
#                 progetto.centro_di_costo,
#                 progetto.azienda,
#                 progetto.stato,
#                 progetto.display_date or progetto.data_creazione,
#                 progetto.importo,
#                 progetto.importo_parz,
#             ]
#         )

#     # ------------------------------
#     # Excel table
#     # ------------------------------

#     data_last_row = 1 + len(projects)  # header + data rows
#     last_col = ws.max_column
#     last_col_letter = get_column_letter(last_col)

#     if projects:
#         table = Table(
#             displayName="ProgettiTable",
#             ref=f"A1:{last_col_letter}{data_last_row}",
#         )

#         table.tableStyleInfo = TableStyleInfo(
#             name="TableStyleMedium2",
#             showFirstColumn=False,
#             showLastColumn=False,
#             showRowStripes=False,
#             showColumnStripes=False,
#         )

#         ws.add_table(table)

#     # empty row
#     ws.append([])

#     # total rows
#     ws.append(["", "", "", "", "", "", "Totale imponibile", totale_importo, ""])
#     ws.append(["", "", "", "", "", "", "Totale entrate", "", totale_importo_parz])

#     # styles
#     from openpyxl.styles import Font, PatternFill

#     header_fill = PatternFill(
#         start_color="4F81BD", end_color="4F81BD", fill_type="solid"
#     )
#     header_font = Font(bold=True, color="FFFFFF")

#     total_fill = PatternFill(
#         start_color="D9D9D9", end_color="D9D9D9", fill_type="solid"
#     )
#     total_font = Font(bold=True)

#     # header row
#     for cell in ws[1]:
#         cell.fill = header_fill
#         cell.font = header_font

#     # last 2 rows = totals
#     for row in ws.iter_rows(min_row=ws.max_row - 1, max_row=ws.max_row):
#         for cell in row:
#             cell.fill = total_fill
#             cell.font = total_font

#     output = BytesIO()
#     wb.save(output)
#     output.seek(0)

#     return StreamingResponse(
#         output,
#         media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
#         headers={"Content-Disposition": 'attachment; filename="progetti.xlsx"'},
#     )


@router.post("/export-excel-importo-mensile/V2")
def export_progetti_excel(
    db: Session = Depends(get_db),
    include_completed: bool = False,
    include_suspended: bool = False,
    tecnico: str | None = None,
    cliente_nome: str | None = None,
    status: int | None = Query(None, ge=0, le=100),
    fornitore: str | None = None,
    azienda: str | None = None,
    stato: str | None = None,
    commerciale: str | None = None,
    importo_parz: str | None = None,
    importo: str | None = None,
    data_da: date | None = None,
    data_a: date | None = None,
):

    stato_upper = func.upper(func.coalesce(Progetti.stato, ""))

    stato_priority = case(
        (stato_upper == "VALIDATO", 1),
        (stato_upper == "INVIATO", 2),
        (stato_upper == "ATTESA", 3),
        (stato_upper.in_(["ATTIVO", "SOSPESO", STATO_RILIEVO_IN_CORSO]), 4),
        else_=999,
    )

    is_completed_expr = and_(
        func.coalesce(Progetti.status_percent, 0) == 100,
        stato_upper == "VALIDATO",
    )

    filters = []

    add_filters(
        filters=filters,
        tecnico=tecnico,
        cliente_nome=cliente_nome,
        status=status,
        fornitore=fornitore,
        azienda=azienda,
        commerciale=commerciale,
        stato=stato,
        importo_parz=importo_parz,
        importo=importo,
    )

    if data_da:
        filters.append(func.date(Progetti.data_cambiamento_stato) >= data_da)

    if data_a:
        filters.append(func.date(Progetti.data_cambiamento_stato) <= data_a)

    if not include_suspended:
        filters.append(stato_upper != "SOSPESO")

    if not include_completed:
        filters.append(~is_completed_expr)

    # Get ALL matching projects same as proj/v2 order — no pagination

    stmt = (
        select(Progetti, Cliente)
        .join(Cliente, Progetti.cliente_id == Cliente.id)
        .where(*filters)
        .order_by(
            stato_priority.asc(),
            Progetti.data_creazione.asc().nullslast(),
        )
    )

    results = db.exec(stmt).all()

    wb = Workbook()
    ws = wb.active
    ws.title = "Progetti"

    headers = [
        "Committente",
        "Tecnico",
        "Commerciale",
        "Città",
        "Azienda",
        "Stato",
        "Data",
        "Importo",
        "Importo Parziale",
    ]
    ws.append(headers)

    totale_importo = 0
    totale_importo_parz = 0

    for progetto, cliente in results:

        totale_importo += progetto.importo or 0
        totale_importo_parz += progetto.importo_parz or 0

        cliente_nome = cliente.nome_cliente

        data_excel = progetto.data_cambiamento_stato

        if data_excel and data_excel.tzinfo is not None:
            data_excel = data_excel.replace(tzinfo=None)

        tecnico = progetto.tecnico

        ws.append(
            [
                cliente_nome,
                tecnico,
                progetto.commerciale,
                progetto.centro_di_costo,
                progetto.azienda,
                progetto.stato,
                data_excel,
                progetto.importo,
                progetto.importo_parz,
            ]
        )

    # ------------------------------
    # Excel table
    # ------------------------------

    data_last_row = 1 + len(results)  # header + data rows
    last_col = ws.max_column
    last_col_letter = get_column_letter(last_col)

    if results:
        table = Table(
            displayName="ProgettiTable",
            ref=f"A1:{last_col_letter}{data_last_row}",
        )

        table.tableStyleInfo = TableStyleInfo(
            name="TableStyleMedium2",
            showFirstColumn=False,
            showLastColumn=False,
            showRowStripes=False,
            showColumnStripes=False,
        )

        ws.add_table(table)

    # empty row
    ws.append([])

    # total rows
    ws.append(["", "", "", "", "", "", "Totale imponibile", totale_importo, ""])
    ws.append(["", "", "", "", "", "", "Totale entrate", "", totale_importo_parz])

    # styles
    from openpyxl.styles import Font, PatternFill

    header_fill = PatternFill(
        start_color="4F81BD", end_color="4F81BD", fill_type="solid"
    )
    header_font = Font(bold=True, color="FFFFFF")

    total_fill = PatternFill(
        start_color="D9D9D9", end_color="D9D9D9", fill_type="solid"
    )
    total_font = Font(bold=True)

    # header row
    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = header_font

    # last 2 rows = totals
    for row in ws.iter_rows(min_row=ws.max_row - 1, max_row=ws.max_row):
        for cell in row:
            cell.fill = total_fill
            cell.font = total_font

    output = BytesIO()
    wb.save(output)
    output.seek(0)

    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="progetti.xlsx"'},
    )


def _parse_importo_it(value: str | None) -> float | None:
    """'2.455,00' -> 2455.0 ; empty/invalid -> None"""
    if not value or not value.strip():
        return None
    try:
        return float(value.strip().replace(".", "").replace(",", "."))
    except ValueError:
        return None


def _parse_display_date(value: str | None):
    """'12 Nov 2026' (display_date of /progetti/v2) -> date ; empty -> None ; unknown format -> original text"""
    if not value or not value.strip():
        return None
    try:
        return datetime.strptime(value.strip(), "%d %b %Y").date()
    except ValueError:
        return value


def _parse_iso_date(value: str | None):
    """'2026-11-12T00:00:00' -> date ; empty -> None ; unknown format -> original text"""
    if not value or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.strip()).date()
    except ValueError:
        return value


# Excel of the projects selected in the frontend: the body is the list of items
# shown in the table (/progetti/v2 or /progetti/new_api/v1). Data comes from the body.
@router.post("/export-excel-progetti-selezionati")
def export_excel_progetti_selezionati(
    projects: List[ProgettoSelezionatoExport],
    db: Session = Depends(get_db),
):

    if not projects:
        raise HTTPException(status_code=400, detail="Nessun progetto da esportare")

    wb = Workbook()
    ws = wb.active
    ws.title = "Progetti"

    headers = [
        "Committente",
        "Tecnico",
        "Commerciale",
        "Azienda",
        "Stato",
        "Data",
        "Data primo pagamento",
        "Importo",
        "Importo Parziale",
    ]
    ws.append(headers)

    totale_importo = 0
    totale_importo_parz = 0

    for progetto in projects:

        importo = _parse_importo_it(progetto.display_importo)
        importo_parz = _parse_importo_it(progetto.display_importo_parz)
        totale_importo += importo or 0
        totale_importo_parz += importo_parz or 0

        cliente_nome = (
            progetto.cliente.nome_cliente
            if progetto.cliente and progetto.cliente.nome_cliente
            else progetto.nome_cliente
        )

        ws.append(
            [
                cliente_nome,
                progetto.tecnico or None,
                progetto.commerciale,
                progetto.azienda,
                progetto.stato,
                _parse_display_date(progetto.display_date),
                _parse_iso_date(progetto.data_primo_pagamento),
                importo,
                importo_parz,
            ]
        )

    # ------------------------------
    # Excel table
    # ------------------------------

    data_last_row = 1 + len(projects)  # header + data rows
    last_col_letter = get_column_letter(len(headers))

    table = Table(
        displayName="ProgettiTable",
        ref=f"A1:{last_col_letter}{data_last_row}",
    )
    table.tableStyleInfo = TableStyleInfo(
        name="TableStyleMedium2",
        showFirstColumn=False,
        showLastColumn=False,
        showRowStripes=False,
        showColumnStripes=False,
    )
    ws.add_table(table)

    # formats: dates (Data, Data primo pagamento) and amounts (Importo, Importo Parziale)
    for row in ws.iter_rows(min_row=2, max_row=data_last_row):
        row[5].number_format = "DD/MM/YYYY"
        row[6].number_format = "DD/MM/YYYY"
        row[7].number_format = "#,##0.00"
        row[8].number_format = "#,##0.00"

    # empty row
    ws.append([])

    # total rows
    ws.append([""] * 6 + ["Totale imponibile", totale_importo, ""])
    ws.append([""] * 6 + ["Totale entrate", "", totale_importo_parz])

    header_fill = PatternFill(
        start_color="4F81BD", end_color="4F81BD", fill_type="solid"
    )
    header_font = Font(bold=True, color="FFFFFF")

    total_fill = PatternFill(
        start_color="D9D9D9", end_color="D9D9D9", fill_type="solid"
    )
    total_font = Font(bold=True)

    # header row
    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = header_font

    # last 2 rows = totals
    for row in ws.iter_rows(min_row=ws.max_row - 1, max_row=ws.max_row):
        for cell in row:
            cell.fill = total_fill
            cell.font = total_font
        row[7].number_format = "#,##0.00"
        row[8].number_format = "#,##0.00"

    # column widths
    widths = [30, 15, 20, 22, 11, 12, 20, 14, 16]
    for i, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = width

    output = BytesIO()
    wb.save(output)
    output.seek(0)

    # new_api now marks projects already exported (greyed out in the frontend)
    exported_ids = [p.id for p in projects if p.id is not None]
    if exported_ids:
        db.exec(update(Progetti).where(Progetti.id.in_(exported_ids)).values(new_api=True))
        db.commit()

    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="progetti_selezionati.xlsx"'},
    )


@router.get("/v2")
def read_progettiV2(
    db: Session = Depends(get_db),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    include_completed: bool = False,
    include_suspended: bool = False,
    tecnico: str | None = None,
    cliente_nome: str | None = None,
    status: int | None = Query(None, ge=0, le=100),
    fornitore: str | None = None,
    azienda: str | None = None,
    stato: str | None = None,
    commerciale: str | None = None,
    importo_parz: str | None = None,
    importo: str | None = None,
    sort_tecnico: bool = False,
    data_da: date | None = None,
    data_a: date | None = None,
):
    offset = (page - 1) * page_size

    stato_upper = func.upper(func.coalesce(Progetti.stato, ""))

    stato_priority = case(
        (stato_upper == "VALIDATO", 1),
        (stato_upper == "INVIATO", 2),
        (stato_upper == "ATTESA", 3),
        (stato_upper.in_(["ATTIVO", "SOSPESO", STATO_RILIEVO_IN_CORSO]), 4),
        else_=999,
    )

    is_completed_expr = and_(
        func.coalesce(Progetti.status_percent, 0) == 100,
        stato_upper == "VALIDATO",
    )

    filters = []
    add_filters(
        filters=filters,
        tecnico=tecnico,
        cliente_nome=cliente_nome,
        status=status,
        fornitore=fornitore,
        azienda=azienda,
        commerciale=commerciale,
        stato=stato,
        importo_parz=importo_parz,
        importo=importo,
    )

    if data_da:
        filters.append(func.date(Progetti.data_cambiamento_stato) >= data_da)
    if data_a:
        filters.append(func.date(Progetti.data_cambiamento_stato) <= data_a)

    if not include_suspended:
        filters.append(stato_upper != "SOSPESO")
    if not include_completed:
        filters.append(~is_completed_expr)

    total = db.exec(
        select(func.count(Progetti.id))
        .select_from(Progetti)
        .join(Cliente, Progetti.cliente_id == Cliente.id)
        .where(*filters)
    ).one()

    filtered_importo = db.exec(
        select(func.coalesce(func.sum(Progetti.importo), 0))
        .select_from(Progetti)
        .join(Cliente, Progetti.cliente_id == Cliente.id)
        .where(*filters)
    ).one()

    if total == 0:
        return {
            "items": [],
            "total": 0,
            "page": page,
            "page_size": page_size,
            "total_pages": 0,
            "filtered_importo": 0,
        }

    if sort_tecnico:
        tecnico_empty_first = case(
            (
                func.trim(func.coalesce(Progetti.tecnico, "")) == "",
                0,
            ),
            else_=1,
        )

        order_by_clause = [
            tecnico_empty_first.asc(),  # empty/null first
            func.lower(func.coalesce(Progetti.tecnico, "")).asc(),  # alphabetical
            Progetti.data_creazione.asc().nullslast(),  # tie-breaker
        ]
    else:
        order_by_clause = [
            stato_priority.asc(),
            Progetti.data_creazione.asc().nullslast(),
        ]

    stmt = (
        select(Progetti)
        .join(Cliente, Progetti.cliente_id == Cliente.id)
        .where(*filters)
        .options(
            load_only(
                Progetti.id,
                Progetti.progetto_id,
                Progetti.upload_id,
                Progetti.upload_id_progetto_files,
                Progetti.contratti_extra,
                Progetti.tecnico,
                Progetti.stato,
                Progetti.commerciale,
                Progetti.azienda,
                Progetti.note,
                Progetti.centro_di_costo,
                Progetti.cliente_id,
                Progetti.data_cambiamento_stato,
                Progetti.data_creazione,
                Progetti.importo,
                Progetti.importo_parz,
                Progetti.status_percent,
                Progetti.taglia_progetto,
                Progetti.note_taglia,
                Progetti.new_api,
                Progetti.data_primo_pagamento,
            ),
            joinedload(Progetti.cliente).load_only(
                Cliente.id,
                Cliente.nome_cliente,
                Cliente.citta,
                Cliente.indirizzo,
                Cliente.numero_tel,
                Cliente.centro_di_costo,
                Cliente.contatti,
                Cliente.note,
                Cliente.data_creazione,
            ),
            selectinload(Progetti.fornitori_links)
            .selectinload(ProgettoFornitoreLink.fornitore)
            .load_only(
                Fornitore.id,
                Fornitore.nome_cliente,
                Fornitore.indirizzo,
                Fornitore.citta,
                Fornitore.numero_tel,
                Fornitore.sito,
                Fornitore.contatti,
                Fornitore.data_creazione,
            ),
        )
        .order_by(*order_by_clause)
        .offset(offset)
        .limit(page_size)
    )

    progetti = db.exec(stmt).all()

    def _format_currency(val) -> str:
        return (
            f"{val:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
            if val is not None
            else "0,00"
        )

    items = []
    for p in progetti:
        c = p.cliente
        cliente_dict = (
            {
                "id": c.id,
                "nome_cliente": c.nome_cliente,
                "citta": c.citta,
                "indirizzo": c.indirizzo,
                "numero_tel": c.numero_tel,
                "centro_di_costo": c.centro_di_costo,
                "contatti": c.contatti,
                "note": c.note,
                "data_creazione_cliente": c.data_creazione,
            }
            if c
            else None
        )

        stato_upper_val = (p.stato or "").upper()
        status_percent = int(p.status_percent or 0)

        fornitori = [
            {
                "id": f.fornitore.id,
                "nome_fornitore": f.fornitore.nome_cliente,
                "indirizzo": f.fornitore.indirizzo,
                "citta": f.fornitore.citta,
                "numero_tel": f.fornitore.numero_tel,
                "sito": f.fornitore.sito,
                "contatti": f.fornitore.contatti,
                "data_creazione_fornitore": f.fornitore.data_creazione,
                "contratti": f.contratti,
                "rilievi_misure": f.rilievi_misure,
                "prodotti_fornitore": f.prodotti_fornitore or [],
                "display_prodotti": ", ".join(
                    f"{prod['nome']} ({prod['quantita']})"
                    for prod in (f.prodotti_fornitore or [])
                )
                or "—",
                "note": f.note,
            }
            for f in p.fornitori_links
            if f.fornitore
        ]

        items.append(
            {
                "id": p.id,
                "progetto": p.progetto_id,
                "upload_id": p.upload_id,
                "upload_id_progetto_files": p.upload_id_progetto_files,
                "contratti_extra": p.contratti_extra,
                "tecnico": p.tecnico,
                "stato": p.stato,
                "commerciale": p.commerciale,
                "azienda": p.azienda,
                "note": p.note,
                "centro_di_costo": p.centro_di_costo,
                "cliente_id": p.cliente_id,
                "data_cambiamento_stato": p.data_cambiamento_stato,
                "data_creazione": p.data_creazione,
                "data_primo_pagamento": p.data_primo_pagamento,
                "new_api": bool(p.new_api),
                "taglia_progetto": p.taglia_progetto,
                "note_taglia": p.note_taglia,
                "importo": p.importo,
                "importo_parz": p.importo_parz,
                "display_date": (
                    p.data_creazione.strftime("%d %b %Y") if p.data_creazione else ""
                ),
                "display_importo": _format_currency(p.importo),
                "display_importo_parz": _format_currency(p.importo_parz),
                "supplier_names": ", ".join(f["nome_fornitore"] for f in fornitori),
                "cliente": cliente_dict,
                "fornitori": fornitori,
                "status_percent": status_percent,
                "is_completed": status_percent == 100 and stato_upper_val == "VALIDATO",
            }
        )

    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": (total + page_size - 1) // page_size,
        "filtered_importo": filtered_importo,
    }


# Clone of read_progettiV2 (all projects, old and new_api),
# with an optional filter on data_primo_pagamento.
@router.get("/new_api/v1")
def read_progetti_new_api_v1(
    db: Session = Depends(get_db),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    include_completed: bool = False,
    include_suspended: bool = False,
    tecnico: str | None = None,
    cliente_nome: str | None = None,
    status: int | None = Query(None, ge=0, le=100),
    fornitore: str | None = None,
    azienda: str | None = None,
    stato: str | None = None,
    commerciale: str | None = None,
    importo_parz: str | None = None,
    importo: str | None = None,
    sort_tecnico: bool = False,
    data_da: date | None = None,
    data_a: date | None = None,
    data_primo_pagamento: bool | None = Query(
        None,
        description="true: only with data_primo_pagamento, false: only data_primo_pagamento NULL, omitted: all",
    ),
    include_bloccato: bool = Query(
        True,
        description="false: hide projects with stato BLOCCATO (acquisizione 'Show Bloccato' toggle)",
    ),
    include_esterni: bool = Query(
        True,
        description="false: hide projects assigned to external tecnici (Tec. Milano, Tigullio Design)",
    ),
):
    offset = (page - 1) * page_size

    stato_upper = func.upper(func.coalesce(Progetti.stato, ""))

    # The frontend sends data_primo_pagamento=false for acquisizione, true for codifica.
    if data_primo_pagamento is False:
        # acquisizione: BLOCCATO, RILIEVO IN CORSO, (IN) ATTESA, ATTESA PAGAMENTO;
        # unknown stati go with RILIEVO IN CORSO, which is how the frontend shows them.
        # Inside each stato newest project first.
        stato_priority = case(
            (stato_upper == "BLOCCATO", 1),
            (stato_upper.in_(["ATTESA", "IN ATTESA"]), 3),
            (stato_upper == "ATTESA PAGAMENTO", 4),
            else_=2,
        )
        date_order = Progetti.data_creazione.desc().nullslast()
    else:
        # codifica: VALIDATO, SOSPESO, INVIATO, ATTESA, ATTIVO, then the rest.
        # Inside each stato oldest payment first.
        stato_priority = case(
            (stato_upper == "VALIDATO", 1),
            (stato_upper == "SOSPESO", 2),
            (stato_upper == "INVIATO", 3),
            (stato_upper == "ATTESA", 4),
            (stato_upper == "ATTIVO", 5),
            else_=999,
        )
        date_order = Progetti.data_primo_pagamento.asc().nullslast()

    is_completed_expr = and_(
        func.coalesce(Progetti.status_percent, 0) == 100,
        stato_upper == "VALIDATO",
    )

    filters = []
    add_filters(
        filters=filters,
        tecnico=tecnico,
        cliente_nome=cliente_nome,
        status=status,
        fornitore=fornitore,
        azienda=azienda,
        commerciale=commerciale,
        stato=stato,
        importo_parz=importo_parz,
        importo=importo,
    )

    if data_da:
        filters.append(func.date(Progetti.data_cambiamento_stato) >= data_da)
    if data_a:
        filters.append(func.date(Progetti.data_cambiamento_stato) <= data_a)

    if data_primo_pagamento is True:
        filters.append(Progetti.data_primo_pagamento.is_not(None))
    elif data_primo_pagamento is False:
        filters.append(Progetti.data_primo_pagamento.is_(None))

    if not include_suspended:
        filters.append(stato_upper != "SOSPESO")
    if not include_completed:
        filters.append(~is_completed_expr)
    if not include_bloccato:
        filters.append(stato_upper != "BLOCCATO")
    if not include_esterni:
        filters.append(
            func.lower(func.trim(func.coalesce(Progetti.tecnico, ""))).notin_(
                ["tec. milano", "tigullio design"]
            )
        )

    total = db.exec(
        select(func.count(Progetti.id))
        .select_from(Progetti)
        .join(Cliente, Progetti.cliente_id == Cliente.id)
        .where(*filters)
    ).one()

    filtered_importo = db.exec(
        select(func.coalesce(func.sum(Progetti.importo), 0))
        .select_from(Progetti)
        .join(Cliente, Progetti.cliente_id == Cliente.id)
        .where(*filters)
    ).one()

    if total == 0:
        return {
            "items": [],
            "total": 0,
            "page": page,
            "page_size": page_size,
            "total_pages": 0,
            "filtered_importo": 0,
        }

    if sort_tecnico:
        tecnico_empty_first = case(
            (
                func.trim(func.coalesce(Progetti.tecnico, "")) == "",
                0,
            ),
            else_=1,
        )

        order_by_clause = [
            tecnico_empty_first.asc(),  # empty/null first
            func.lower(func.coalesce(Progetti.tecnico, "")).asc(),  # alphabetical
            Progetti.data_creazione.asc().nullslast(),  # tie-breaker
        ]
    else:
        # id keeps the order stable across pages
        order_by_clause = [stato_priority.asc(), date_order, Progetti.id.asc()]

    stmt = (
        select(Progetti)
        .join(Cliente, Progetti.cliente_id == Cliente.id)
        .where(*filters)
        .options(
            load_only(
                Progetti.id,
                Progetti.progetto_id,
                Progetti.upload_id,
                Progetti.upload_id_progetto_files,
                Progetti.contratti_extra,
                Progetti.tecnico,
                Progetti.stato,
                Progetti.commerciale,
                Progetti.azienda,
                Progetti.note,
                Progetti.centro_di_costo,
                Progetti.cliente_id,
                Progetti.data_cambiamento_stato,
                Progetti.data_creazione,
                Progetti.importo,
                Progetti.importo_parz,
                Progetti.status_percent,
                Progetti.taglia_progetto,
                Progetti.note_taglia,
                Progetti.new_api,
                Progetti.data_primo_pagamento,
            ),
            joinedload(Progetti.cliente).load_only(
                Cliente.id,
                Cliente.nome_cliente,
                Cliente.citta,
                Cliente.indirizzo,
                Cliente.numero_tel,
                Cliente.centro_di_costo,
                Cliente.contatti,
                Cliente.note,
                Cliente.data_creazione,
            ),
            selectinload(Progetti.fornitori_links)
            .selectinload(ProgettoFornitoreLink.fornitore)
            .load_only(
                Fornitore.id,
                Fornitore.nome_cliente,
                Fornitore.indirizzo,
                Fornitore.citta,
                Fornitore.numero_tel,
                Fornitore.sito,
                Fornitore.contatti,
                Fornitore.data_creazione,
            ),
        )
        .order_by(*order_by_clause)
        .offset(offset)
        .limit(page_size)
    )

    progetti = db.exec(stmt).all()

    def _format_currency(val) -> str:
        return (
            f"{val:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
            if val is not None
            else "0,00"
        )

    items = []
    for p in progetti:
        c = p.cliente
        cliente_dict = (
            {
                "id": c.id,
                "nome_cliente": c.nome_cliente,
                "citta": c.citta,
                "indirizzo": c.indirizzo,
                "numero_tel": c.numero_tel,
                "centro_di_costo": c.centro_di_costo,
                "contatti": c.contatti,
                "note": c.note,
                "data_creazione_cliente": c.data_creazione,
            }
            if c
            else None
        )

        stato_upper_val = (p.stato or "").upper()
        status_percent = int(p.status_percent or 0)

        fornitori = [
            {
                "id": f.fornitore.id,
                "nome_fornitore": f.fornitore.nome_cliente,
                "indirizzo": f.fornitore.indirizzo,
                "citta": f.fornitore.citta,
                "numero_tel": f.fornitore.numero_tel,
                "sito": f.fornitore.sito,
                "contatti": f.fornitore.contatti,
                "data_creazione_fornitore": f.fornitore.data_creazione,
                "contratti": f.contratti,
                "rilievi_misure": f.rilievi_misure,
                "prodotti_fornitore": f.prodotti_fornitore or [],
                "display_prodotti": ", ".join(
                    f"{prod['nome']} ({prod['quantita']})"
                    for prod in (f.prodotti_fornitore or [])
                )
                or "—",
                "note": f.note,
            }
            for f in p.fornitori_links
            if f.fornitore
        ]

        items.append(
            {
                "id": p.id,
                "progetto": p.progetto_id,
                "upload_id": p.upload_id,
                "upload_id_progetto_files": p.upload_id_progetto_files,
                "contratti_extra": p.contratti_extra,
                "tecnico": p.tecnico,
                "stato": p.stato,
                "commerciale": p.commerciale,
                "azienda": p.azienda,
                "note": p.note,
                "centro_di_costo": p.centro_di_costo,
                "cliente_id": p.cliente_id,
                "data_cambiamento_stato": p.data_cambiamento_stato,
                "data_creazione": p.data_creazione,
                "data_primo_pagamento": p.data_primo_pagamento,
                "new_api": bool(p.new_api),
                "taglia_progetto": p.taglia_progetto,
                "note_taglia": p.note_taglia,
                "importo": p.importo,
                "importo_parz": p.importo_parz,
                "display_date": (
                    p.data_creazione.strftime("%d %b %Y") if p.data_creazione else ""
                ),
                "display_importo": _format_currency(p.importo),
                "display_importo_parz": _format_currency(p.importo_parz),
                "supplier_names": ", ".join(f["nome_fornitore"] for f in fornitori),
                "cliente": cliente_dict,
                "fornitori": fornitori,
                "status_percent": status_percent,
                "is_completed": status_percent == 100 and stato_upper_val == "VALIDATO",
            }
        )

    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": (total + page_size - 1) // page_size,
        "filtered_importo": filtered_importo,
    }


@router.get("/tecnici-workload")
def get_tecnici_workload(db: Session = Depends(get_db)):
    tecnici = ["Davide", "Matteo", "Mirko", "Lorenzo", "Silvia"]

    now = datetime.now()
    month_start = datetime(now.year, now.month, 1)

    if now.month == 12:
        next_month_start = datetime(now.year + 1, 1, 1)
    else:
        next_month_start = datetime(now.year, now.month + 1, 1)

    # Always normalize to text first, so it works whether DB column is text or timestamp
    raw_date_text = func.trim(
        func.coalesce(cast(Progetti.data_cambiamento_stato, String), "")
    )

    safe_data_cambiamento = case(
        (
            raw_date_text.op("~")(r"^\d{4}-\d{2}-\d{2}"),
            cast(raw_date_text, DateTime()),
        ),
        else_=None,
    )

    stmt = (
        select(
            Progetti.tecnico.label("tecnico"),
            func.count()
            .filter(Progetti.stato.in_(["ATTIVO", "ATTESA"]))
            .label("inCaricoCount"),
            func.coalesce(
                func.sum(Progetti.importo).filter(
                    Progetti.stato.in_(["ATTIVO", "ATTESA"])
                ),
                0,
            ).label("inCaricoImporto"),
            func.count()
            .filter(
                and_(
                    Progetti.stato == "INVIATO",
                    safe_data_cambiamento >= month_start,
                    safe_data_cambiamento < next_month_start,
                )
            )
            .label("gestitiMeseCount"),
            func.coalesce(
                func.sum(Progetti.importo).filter(
                    and_(
                        Progetti.stato == "VALIDATO",
                        safe_data_cambiamento >= month_start,
                        safe_data_cambiamento < next_month_start,
                    )
                ),
                0,
            ).label("validatiMeseImporto"),
        )
        .where(Progetti.tecnico.in_(tecnici))
        .group_by(Progetti.tecnico)
    )

    rows = db.exec(stmt).all()

    rows_map = {
        row.tecnico: {
            "tecnico": row.tecnico,
            "inCaricoCount": int(row.inCaricoCount or 0),
            "inCaricoImporto": float(row.inCaricoImporto or 0),
            "gestitiMeseCount": int(row.gestitiMeseCount or 0),
            "validatiMeseImporto": float(row.validatiMeseImporto or 0),
        }
        for row in rows
    }

    items = [
        rows_map.get(
            tecnico,
            {
                "tecnico": tecnico,
                "inCaricoCount": 0,
                "inCaricoImporto": 0,
                "gestitiMeseCount": 0,
                "validatiMeseImporto": 0,
            },
        )
        for tecnico in tecnici
    ]

    return {
        "items": items,
        "month": now.month,
        "year": now.year,
    }


ALLOWED_FIELDS = [
    "note",
    "data_cambiamento_stato",
    "tecnico",
    "stato",
    "taglia_progetto",
    "note_taglia",
]


@router.put("/{id}/field", response_model=ProgettiRead)
def update_single_progetto_field(
    id: int,
    field: str,
    value: str | None,
    db: Session = Depends(get_db),
):

    # print("UPDATE FIELD:", id, field, value)

    progetto = db.get(
        Progetti, id
    )  # manually created proj don't have progetto_id, but just id
    if not progetto:
        raise HTTPException(status_code=404, detail="Progetto not found")

    if not hasattr(Progetti, field):
        raise HTTPException(
            status_code=400, detail=f"Field '{field}' not found on Progetti model"
        )

    if field not in ALLOWED_FIELDS:
        raise HTTPException(
            status_code=400,
            detail=f"Field '{field}' is not allowed to be updated. Allowed fields: {ALLOWED_FIELDS}",
        )

    try:

        # set data cambiamento stato
        old_stato = progetto.stato
        setattr(progetto, field, value)
        if field == "stato" and old_stato != value:
            progetto.data_cambiamento_stato = datetime.now(timezone.utc)

        db.add(progetto)
        db.commit()
        db.refresh(progetto)
        return progetto
    except Exception as e:
        db.rollback()
        # print("UPDATE ERROR:", repr(e))
        raise HTTPException(status_code=500, detail=str(e))


# Get one
@router.get("/{progetto_id}")
def read_progetto(progetto_id: int, db: Session = Depends(get_db)):
    progetto = db.get(Progetti, progetto_id)
    if not progetto:
        raise HTTPException(status_code=404, detail="Progetto not found")

    # Fetch cliente
    cliente = db.get(Cliente, progetto.cliente_id)
    cliente_dict = (
        {
            "id": cliente.id,
            "upload_id": progetto.upload_id,
            "upload_id_progetto_files": progetto.upload_id_progetto_files,
            "contratti_extra": progetto.contratti_extra,
            "nome_cliente": cliente.nome_cliente,
            "citta": cliente.citta,
            "indirizzo": cliente.indirizzo,
            "numero_tel": cliente.numero_tel,
            "centro_di_costo": cliente.centro_di_costo,
            "contatti": cliente.contatti,
            "note": cliente.note,
            "data_creazione_cliente": cliente.data_creazione,
        }
        if cliente
        else {}
    )

    # Fetch linked fornitori
    links = db.exec(
        select(ProgettoFornitoreLink).where(
            ProgettoFornitoreLink.progetto_id == progetto_id
        )
    ).all()

    fornitori_data = []
    for link in links:
        fornitore = db.get(Fornitore, link.fornitore_id)
        if fornitore:
            fornitori_data.append(
                {
                    "id": fornitore.id,
                    "nome_fornitore": fornitore.nome_cliente,
                    "indirizzo": fornitore.indirizzo,
                    "citta": fornitore.citta,
                    "numero_tel": fornitore.numero_tel,
                    "sito": fornitore.sito,
                    "contatti": fornitore.contatti,
                    "data_creazione_fornitore": fornitore.data_creazione,
                    "contratti": link.contratti,
                    "rilievi_misure": link.rilievi_misure,
                    "prodotti_fornitore": link.prodotti_fornitore,
                }
            )

    return {
        "id": progetto.id,
        "tecnico": progetto.tecnico,
        "stato": progetto.stato,
        "data_cambiamento_stato": progetto.data_cambiamento_stato,
        "commerciale": progetto.commerciale,
        "cliente_id": progetto.cliente_id,
        "data_creazione": progetto.data_creazione,
        "data_primo_pagamento": progetto.data_primo_pagamento,
        "new_api": bool(progetto.new_api),
        "importo": progetto.importo,
        "importo_parz": progetto.importo_parz,
        "cliente": cliente_dict,
        "fornitori": fornitori_data,
    }


# Modify one
@router.put("/{progetto_id}", response_model=ProgettiRead)
def update_progetto(
    progetto_id: int, progetto_update: ProgettiUpdate, db: Session = Depends(get_db)
):
    progetto = db.get(Progetti, progetto_id)
    if not progetto:
        raise HTTPException(status_code=404, detail="Progetto not found")

    # Update base fields
    progetto_data = progetto_update.dict(exclude_unset=True, exclude={"fornitori"})
    had_pagamento = progetto.data_primo_pagamento is not None

    # data_rilievo_misure records the FIRST Rilievo Misure upload: never overwrite it
    if progetto.data_rilievo_misure is not None:
        progetto_data.pop("data_rilievo_misure", None)

    for key, value in progetto_data.items():
        setattr(progetto, key, value)

    # first payment date = moves to codifica: clear the Tigullio Design tecnico
    if (
        not had_pagamento
        and progetto.data_primo_pagamento is not None
        and (progetto.tecnico or "").strip().lower() == TECNICO_CLEARED_IN_CODIFICA
    ):
        progetto.tecnico = ""
    db.add(progetto)

    # Update fornitori links if provided
    if progetto_update.fornitori is not None:
        # Remove existing links
        existing_links = db.exec(
            select(ProgettoFornitoreLink).where(
                ProgettoFornitoreLink.progetto_id == progetto_id
            )
        ).all()
        previous_importi = {link.fornitore_id: link.importo for link in existing_links}
        for link in existing_links:
            db.delete(link)

        # Add new links
        for f in progetto_update.fornitori:
            new_link = ProgettoFornitoreLink(
                progetto_id=progetto_id,
                fornitore_id=f.fornitore_id,
                contratti=[c.model_dump() for c in f.contratti] if f.contratti else [],
                rilievi_misure=(
                    [r.model_dump() for r in f.rilievi_misure]
                    if f.rilievi_misure
                    else []
                ),
                prodotti_fornitore=(
                    [p.model_dump() for p in f.prodotti_fornitore]
                    if f.prodotti_fornitore
                    else []
                ),
                importo=_link_importo(f, previous_importi),
            )
            db.add(new_link)

    db.flush()
    db.refresh(progetto)

    progetto = db.exec(
        select(Progetti)
        .where(Progetti.id == progetto_id)
        .options(selectinload(Progetti.fornitori_links))
    ).first()

    progetto.status_percent = compute_status_percent_db_edit(progetto)
    db.add(progetto)

    db.commit()
    db.refresh(progetto)

    return progetto


# Delete one
@router.delete("/v1/{progetto_id}")
def delete_progetto(progetto_id: int, db: Session = Depends(get_db)):

    print("Deleting progetto", progetto_id)

    progetto = db.get(Progetti, progetto_id)
    if not progetto:
        raise HTTPException(status_code=404, detail="Progetto not found")

    # Bulk delete associated links
    db.exec(
        delete(ProgettoFornitoreLink).where(
            ProgettoFornitoreLink.progetto_id == progetto_id
        )
    )

    # Delete the progetto
    db.delete(progetto)
    db.commit()

    return {"message": f"Progetto {progetto_id} deleted successfully"}


# Delete one
@router.delete("/v2/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_progetto(
    project_id: int,
    db: Session = Depends(get_db),
):

    try:
        # Optional existence check
        exists = db.exec(select(Progetti.id).where(Progetti.id == project_id)).first()

        if not exists:
            raise HTTPException(status_code=404, detail="Project not found")

        # 1) delete schede tecniche
        db.exec(
            delete(SchedaTecnicaPezzo).where(
                SchedaTecnicaPezzo.progetto_id == project_id
            )
        )

        # 2) del dati cantiere
        db.exec(delete(DatiCantiere).where(DatiCantiere.progetto_id == project_id))

        # 1) delete link rows first
        db.exec(
            delete(ProgettoFornitoreLink).where(
                ProgettoFornitoreLink.progetto_id == project_id
            )
        )

        # 2) delete project
        result = db.exec(delete(Progetti).where(Progetti.id == project_id))

        if result.rowcount == 0:
            raise HTTPException(status_code=404, detail="Project not found")

        db.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/recalc_importo_parz")
def recalc_importo_parz(db: Session = Depends(get_db)):
    # Fetch all progetti
    progetti = db.exec(select(Progetti)).all()
    if not progetti:
        raise HTTPException(status_code=404, detail="No progetti found")

    updated = 0
    details = []

    for p in progetti:
        cdc = (p.centro_di_costo or "").strip().lower()
        aliquota = 0.042 if cdc == "genova" else 0.025
        new_importo_parz = (p.importo or 0.0) * aliquota

        old_importo_parz = p.importo_parz or 0.0

        # update only if changed (tolerance avoids float noise)
        if abs(old_importo_parz - new_importo_parz) > 1e-9:
            p.importo_parz = new_importo_parz
            db.add(p)
            updated += 1

        details.append(
            {
                "id": p.id,
                "centro_di_costo": p.centro_di_costo,
                "importo": p.importo,
                "old_importo_parz": old_importo_parz,
                "new_importo_parz": new_importo_parz,
                "changed": abs(old_importo_parz - new_importo_parz) > 1e-9,
            }
        )

    db.commit()

    return {
        "total": len(progetti),
        "updated": updated,
        "details": details,
    }


@router.post("/recalc_status_percent")
def recalc_status_percent(db: Session = Depends(get_db)):
    stmt = select(Progetti).options(selectinload(Progetti.fornitori_links))
    progetti = db.exec(stmt).all()

    if not progetti:
        raise HTTPException(status_code=404, detail="No progetti found")

    updated = 0

    for p in progetti:
        new_status_percent = compute_status_percent_db(p)

        if (p.status_percent or 0) != new_status_percent:
            p.status_percent = new_status_percent
            db.add(p)
            updated += 1

    db.commit()

    return {
        "total": len(progetti),
        "updated": updated,
    }


@router.post("/recalc_status_percent/{project_id}")
def recalc_status_percent_one(project_id: int, db: Session = Depends(get_db)):
    stmt = (
        select(Progetti)
        .where(Progetti.id == project_id)
        .options(selectinload(Progetti.fornitori_links))
    )

    progetto = db.exec(stmt).first()

    if not progetto:
        raise HTTPException(status_code=404, detail="Project not found")

    new_status_percent = compute_status_percent_db(progetto)

    updated = False
    if (progetto.status_percent or 0) != new_status_percent:
        progetto.status_percent = new_status_percent
        updated = True

    db.commit()

    return {
        "project_id": project_id,
        "status_percent": new_status_percent,
        "updated": updated,
    }


DATI_CANTIERE_FORNITORE_ID = 2


def split_importo(old: Progetti, ids: set):
    """
    importo of the new project = parsed cost of the moved suppliers, the original keeps
    the rest; importo_parz is split in the same ratio.
    Returns (importo_new, importo_old, parz_new, parz_old).
    If a moved supplier has no parsed cost, both keep the full importo (old behaviour,
    sums over projects count it twice).
    """
    moved = [l for l in old.fornitori_links if l.fornitore_id in ids]
    if not old.importo or any(l.importo is None for l in moved):
        return old.importo, old.importo, old.importo_parz, old.importo_parz

    importo_new = round(sum(l.importo for l in moved), 2)
    importo_old = round(old.importo - importo_new, 2)
    if old.importo_parz is None:
        return importo_new, importo_old, None, None
    parz_new = round(old.importo_parz * importo_new / old.importo, 2)
    return importo_new, importo_old, parz_new, round(old.importo_parz - parz_new, 2)


@router.post("/{id}/split")
def split_progetto(id: int, body: ProgettoSplitRequest, db: Session = Depends(get_db)):
    """
    Split a project: create a copy (same tecnico, Gesty progetto_id, upload ids, dates)
    and move the selected fornitori to it. The moved links keep their files, prodotti
    and note; they disappear from the original project.
    Schede tecniche and dati_cantiere are NOT copied. The new project gets an empty
    Dati Cantiere link (id=2), which every project has by convention.
    """
    old = db.exec(
        select(Progetti)
        .where(Progetti.id == id)
        .options(selectinload(Progetti.fornitori_links))
    ).first()
    if not old:
        raise HTTPException(status_code=404, detail="Progetto non trovato")

    # selected ids must belong to the project; Dati Cantiere is never moved
    ids = set(body.fornitore_ids) - {DATI_CANTIERE_FORNITORE_ID}
    current = {
        link.fornitore_id
        for link in old.fornitori_links
        if link.fornitore_id != DATI_CANTIERE_FORNITORE_ID
    }
    if not ids or not ids.issubset(current):
        raise HTTPException(status_code=400, detail="Fornitori non validi per questo progetto")
    if ids == current:
        raise HTTPException(
            status_code=400,
            detail="Il progetto originale resterebbe senza fornitori",
        )

    importo_new, importo_old, parz_new, parz_old = split_importo(old, ids)

    try:
        # 1. new project: copy of the original
        new = Progetti(
            progetto_id=old.progetto_id,
            tecnico=old.tecnico,
            azienda=old.azienda,
            centro_di_costo=old.centro_di_costo,
            commerciale=old.commerciale,
            cliente_id=old.cliente_id,
            stato=old.stato,
            data_creazione=old.data_creazione,
            data_cambiamento_stato=old.data_cambiamento_stato,
            data_primo_pagamento=old.data_primo_pagamento,
            importo=importo_new,
            importo_parz=parz_new,
            upload_id=old.upload_id,
            upload_id_progetto_files=old.upload_id_progetto_files,
            contratti_extra=old.contratti_extra,
            new_api=old.new_api,
        )
        db.add(new)
        old.importo, old.importo_parz = importo_old, parz_old
        db.add(old)
        db.flush()  # get new.id without committing
        old_id, new_id = old.id, new.id

        # 2. move the selected fornitori (files, prodotti and note travel with the row)
        db.execute(
            update(ProgettoFornitoreLink)
            .where(
                ProgettoFornitoreLink.progetto_id == old_id,
                ProgettoFornitoreLink.fornitore_id.in_(ids),
            )
            .values(progetto_id=new_id)
        )

        # 3. empty Dati Cantiere link
        db.add(
            ProgettoFornitoreLink(
                progetto_id=new_id,
                fornitore_id=DATI_CANTIERE_FORNITORE_ID,
                contratti=[],
                rilievi_misure=[],
                prodotti_fornitore=[],
            )
        )
        db.flush()

        # 4. recompute status % and taglia for both (they depend on the fornitori)
        db.expire_all()
        progetti = db.exec(
            select(Progetti)
            .where(Progetti.id.in_([old_id, new_id]))
            .options(
                joinedload(Progetti.cliente),
                selectinload(Progetti.fornitori_links),
            )
        ).unique().all()

        result = {}
        for p in progetti:
            p.status_percent = compute_status_percent_db(p)
            p.taglia_progetto = calculate_project_point_db(p)["point_taglia"]
            db.add(p)
            result[p.id] = {
                "status_percent": p.status_percent,
                "taglia_progetto": p.taglia_progetto,
                "fornitori": sorted(l.fornitore_id for l in p.fornitori_links),
                "importo": p.importo,
            }

        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Split fallito: {e}")

    return {
        "old_id": old_id,
        "new_id": new_id,
        "old": result.get(old_id),
        "new": result.get(new_id),
    }

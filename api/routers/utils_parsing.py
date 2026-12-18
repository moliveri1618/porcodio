from datetime import date
import os
import sys
import shutil
from fastapi import UploadFile, HTTPException
from pypdf import PdfReader
import re
from sqlmodel import Session, select
from sqlalchemy import func
import unicodedata
import re
from collections import defaultdict
import io
from sqlalchemy import delete

if os.getenv("GITHUB_ACTIONS"):
    sys.path.append(os.path.dirname(__file__))
from routers.utils_parsing_models import *
from models.clienti import Cliente
from models.fornitori import Fornitore
from models.scheda_tecnica_schema import SchedaTecnicaSchema
from models.tipo_prodotto import TipoProdotto
from models.tipo_prodotto_valori import TipoProdottoValori
from models.tipo_prodotto_valori_dropdown import TipoProdottoValoriDropdown
from models.react_field_type import ReactFieldType
from models.scheda_tecnica_pezzo import SchedaTecnicaPezzo
from models.dati_cantiere import DatiCantiere


############################################
########### DEFINER FUNCTIONS ##############
############################################

def tipologia_infissi_definer(text_line):

    if text_line in tipologia_infisso:
        return tipologia_infisso[text_line]
    else:
        return "None"

def soglia_infissi_definer(text_line):
    if text_line in soglia_infissi:
        return soglia_infissi[text_line]
    elif text_line[:1] in soglia_infissi:
        return soglia_infissi[text_line[:1]]
    else:
        return "None"

def nodo_centrale_definer(text_line):
    if text_line in nodo_centrale:
        return nodo_centrale[text_line]
    else:
        return "None"

def Modello_finestra__cerniere_codice_vetro_infissi_pattern_definer(text_line):
    if text_line in modello_finestra:
        return modello_finestra[text_line], 1
    elif text_line in cerniere:
        return cerniere[text_line], 2
    else:
        return "None", "None"

def colore_pvc_definer(text_line):
    if text_line in colore_pvc:
        return colore_pvc[text_line]
    else:
        return "None"

def modello_finestra_definer(text_line):
    if text_line in modello_finestra:
        return modello_finestra[text_line]
    else:
        return "None"

def cerniere_definer(text_line):
    # print('aa', text_line)
    if text_line[:1] in cerniere:
        # print('aaa', text_line[:1])
        # print('bbbb', cerniere[text_line[:1]])
        return cerniere[text_line[:1]]
    else:
        return "None"

def maniglie_infissi_definer(text_line):
    if text_line in maniglie_infissi:
        return maniglie_infissi[text_line]
    else:
        return "None"

def colore_maniglie_infissi_definer(text_line):
    if text_line in colore_maniglie_infissi:
        return colore_maniglie_infissi[text_line]
    else:
        return "None"

############################################
########### UTILS FUNCTIONS ################
############################################

def normalize_option(value):
    return value.lower().replace(" ", "").replace("-", "").replace("'", "")

def normalize_design(value: str | None) -> str:
    if not value:
        return ""

    return re.sub(r"[^a-z0-9]", "", value.lower().strip())

def extract_numbers(string):
    # Use regex to find all sequences of digits in the string
    numbers = re.findall(r"\d+", string)

    # Convert the found sequences to integers
    numbers = [int(num) for num in numbers]

    return numbers[0]

def clean_design(raw: str) -> str:
    raw = raw.strip()

    # Remove page marker only: Page 1/6, Page 2/6, etc.
    raw = re.sub(r"Page\s+\d+/\d+", "", raw).strip()

    return raw

def get_quantity_and_design(lines, i):
    raw = lines[i - 1].strip() if i - 1 >= 0 else ""

    # Case: "Page 1/62 Infisso"
    # Means page marker "Page 1/6" + "2 Infisso"
    match = re.match(r"^Page\s+\d+/\d+(\d+)\s+(.+)$", raw)
    if match:
        qty = int(match.group(1))
        design = match.group(2).strip()
        return qty, design

    # Remove normal page marker
    raw = re.sub(r"Page\s+\d+/\d+", "", raw).strip()

    # Case: "3 Infisso"
    match = re.match(r"^(\d+)\s+(.+)$", raw)
    if match:
        qty = int(match.group(1))
        design = match.group(2).strip()
        return qty, design

    # Case: previous line is just number
    if i - 2 >= 0 and lines[i - 2].strip().isdigit():
        return int(lines[i - 2].strip()), raw

    return 1, raw

def pdf_to_text_from_upload(file: UploadFile) -> str:
    file.file.seek(0)
    reader = PdfReader(file.file)

    text = ""

    for page in reader.pages:
        text += page.extract_text() or ""

    return text


def pdf_to_text_from_bytes(pdf_bytes: bytes) -> str:
    reader = PdfReader(io.BytesIO(pdf_bytes))

    text = ""

    for page in reader.pages:
        text += page.extract_text() or ""

    return text


def save_pdf(file: UploadFile, folder_name: str) -> str:
    # Directory where this file is located
    script_dir = os.path.dirname(os.path.abspath(__file__))

    # Folder that will contain the PDF
    files_dir = os.path.join(script_dir, folder_name)

    # Delete old folder and contents
    if os.path.exists(files_dir):
        shutil.rmtree(files_dir)

    # Create empty folder
    os.makedirs(files_dir)

    # Full path of uploaded PDF
    file_path = os.path.join(files_dir, file.filename)

    # Save PDF
    with open(file_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)

    return file_path

def clean_and_enumerate(data):
    if data and isinstance(data[0], dict) and not data[0]:
        data = data[1:]  # Remove the first empty dictionary

    enumerated_data = {index + 1: obj for index, obj in enumerate(data)}
    return enumerated_data

def remove_trash(list2):
    res = {k: v for k, v in list2.items() if "ENOVA" not in v}

    return res

def delete_not_infisso(list2):
    for key in list(list2.keys()):
        if list2[key]["Design"].lower() != "infisso":
            del list2[key]

    return list2

def enumerate_properly(list1):
    new_dict = {i + 1: list1[key] for i, key in enumerate(list1)}

    return new_dict

def update_colore_pvc(list):

    # Update the 'Colore PVC' where necessary
    for key, infisso in list.items():
        if infisso.get('Colore PVC') == 'BIANCO LISCIO 01':
            infisso['Colore PVC'] = 'BIANCO EXTRALISCIO 01'

    return list

def append_object(all_obj, res, n_obj):
    if res:
        res["Quantita"] = int(n_obj) if str(n_obj).isdigit() else 1
        all_obj.append(res.copy())

############################################
########### FORNITORI PARSING ##############
############################################

# Article price line: "€ 1.234,56", also glued to a page marker ("Page 2/8€ 0,00")
PREZZO_ARTICOLO_RE = re.compile(r"€\s*(\d{1,3}(?:\.\d{3})*,\d{2})$")


def euro_to_float(value: str) -> float:
    """'1.234,56' -> 1234.56"""
    return float(value.replace("€", "").replace(".", "").replace(",", ".").strip())


def assign_group_price(group: list[dict], prezzo: float):
    """
    A price in the contract closes a group of consecutive article blocks
    (e.g. 4 Infisso blocks + one subtotal). Each block gets an "importo".
    """
    if not group:
        return
    fornitori = {b.get("Fornitore") for b in group}
    if len(fornitori) > 1:
        # shortcut: mixed-supplier group (never seen in contracts), the whole price goes
        # to the first block; the IMPONIBILE check still holds. Split by rule if it shows up.
        print(f"[pdf_rules2] price {prezzo} shared by suppliers {fornitori}", flush=True)
    for j, block in enumerate(group):
        block["importo"] = prezzo if j == 0 else 0.0


def pdf_rules2(context2):
    lines = context2.split("\n")
    all_obj = []
    res = {}
    n_obj = 1
    flag_specifiche_condizioni = 0
    group_start = 0  # first block not priced yet

    for i in range(len(lines)):
        line = lines[i].strip()

        if line == "":
            continue

        prezzo = (
            PREZZO_ARTICOLO_RE.search(line)
            if not flag_specifiche_condizioni and not line.startswith("●")
            else None
        )
        if prezzo:
            append_object(all_obj, res, n_obj)
            res = {}
            assign_group_price(all_obj[group_start:], euro_to_float(prezzo.group(1)))
            group_start = len(all_obj)
            continue

        if line.startswith("●") and "(" in line:
            if "Fornitore" in line:
                append_object(all_obj, res, n_obj)

                res = {}
                n_obj, design = get_quantity_and_design(lines, i)

                res["Design"] = design
                res["Quantita"] = n_obj

            split_string = line.split("(", 1)
            key = split_string[0][1:].strip()
            value = split_string[1].replace(")", "").strip()

            res[key] = value

        if line in ["CONDIZIONI", "SPECIFICHE"] and flag_specifiche_condizioni == 0:
            flag_specifiche_condizioni = 1

            append_object(all_obj, res, n_obj)

            res = {}
            n_obj = 1

    append_object(all_obj, res, n_obj)

    return {"fornitori": all_obj}


def build_importi_fornitori(fornitori, imponibile):
    """
    Cost per supplier = sum of its article prices. Returned only when the sum
    matches the contract IMPONIBILE, otherwise None (never save wrong costs).
    """
    importi = {}
    for f in fornitori:
        fid = f.get("fornitore_id")
        if fid and f.get("importo") is not None:
            importi[fid] = round(importi.get(fid, 0.0) + f["importo"], 2)

    totale = round(sum(importi.values()), 2)
    try:
        imponibile = round(float(imponibile), 2)
    except (TypeError, ValueError):
        imponibile = None

    ok = bool(importi) and imponibile is not None and abs(totale - imponibile) < 0.01
    if not ok:
        print(
            f"[parsing] importi fornitori {totale} != imponibile {imponibile}, ignored",
            flush=True,
        )

    return {
        "importi": importi if ok else None,
        "totale_fornitori": totale,
        "imponibile": imponibile,
        "ok": ok,
    }

############################################
########### CLIENTE PROJ PARSING ###########
############################################

def extract_cliente_info(text_content, db: Session):
    lines = [line.strip() for line in text_content.split("\n")]

    cliente = {
        "nome": "",
        "citta": "",
        "indirizzo": "",
        "numero_tel": "",
        "centro_di_costo": "",
        "pec": "",
        "piva": "",
        "cap": "",
    }

    for i, line in enumerate(lines):

        if line == "COMMITTENTE" and i + 1 < len(lines):
            cliente["nome_cliente"] = lines[i + 1]

        elif line == "INDIRIZZO" and i + 1 < len(lines):
            cliente["indirizzo"] = lines[i + 1]

        elif line == "CITTÀ" and i + 1 < len(lines):
            cliente["citta"] = lines[i + 1]

        elif line in ["CELLULARE", "TELEFONO"] and i + 1 < len(lines):
            value = lines[i + 1]
            if value and value[0].isdigit():
                cliente["numero_tel"] = value

        elif line == "CF / P.IVA" and i + 1 < len(lines):
            value = lines[i + 1]
            cliente["piva"] = value

        elif line == "CAP" and i + 1 < len(lines):
            cliente["cap"] = lines[i + 1]

        elif "FATTURAZIONE ELETTRONICA" in line and i + 1 < len(lines):
            cliente["pec"] = lines[i + 1].strip()

        elif line == "EMAIL" and i + 1 < len(lines):
            value = lines[i + 1]
            if "@" in value:
                cliente["centro_di_costo"] = value

        # stop when products start
        if re.match(r"^\d+\s+Infisso$", line):
            break

    existing_cliente = find_cliente_by_email(cliente["centro_di_costo"], db)
    if existing_cliente:
        cliente["id"] = existing_cliente.id

    return {"Cliente": cliente}

def extract_progetto_info(text_content):
    lines = [line.strip() for line in text_content.split("\n")]

    progetto = {
        "azienda": lines[0] if len(lines) > 0 else "",
        "centro_di_costo": lines[1] if len(lines) > 1 else "",
        "commerciale": "",
        "importo": "",
        "numero": "",
        "data": "",
        "data_primo_pagamento": date.today().isoformat(),
    }

    for i, line in enumerate(lines):

        if line == "ADDETTO" and i + 1 < len(lines):
            progetto["commerciale"] = lines[i + 1]

        if line == "NUMERO" and i + 1 < len(lines):
            progetto["numero"] = lines[i + 1]

        elif line == "DATA" and i + 1 < len(lines):
            progetto["data"] = lines[i + 1]

        elif "IMPONIBILE" in line and i + 1 < len(lines):
            importo = lines[i + 1]

            importo = (
                importo.replace("€", "")
                .replace(".", "")
                .replace(",", ".")
                .strip()
            )

            progetto["importo"] = str(importo)

    return {"Progetto": progetto}

def build_fornitori_dict(list2):
    fornitori = {}

    for item in list2:
        fornitore = item.get("Fornitore")
        prodotto = item.get("Design")
        quantita = item.get("Quantita", 1)

        if not fornitore or not prodotto:
            continue

        if fornitore not in fornitori:
            fornitori[fornitore] = {
                "prodotti": []
            }

        fornitori[fornitore]["prodotti"].append({
            "prodotto": prodotto,
            "quantita": str(quantita)
        })

    return {
        "fornitori": fornitori
    }

def find_cliente_by_email(email: str, db: Session):

    # print('Searching for cliente with email:', email)

    if not email:
        return None

    return db.exec(
        select(Cliente).where(func.lower(Cliente.centro_di_costo) == email.lower())
    ).first()

############################################
########### Fornitore PROJ PARSING #########
############################################

def normalize_name(value: str | None) -> str:
    if not value:
        return ""

    value = value.lower().strip()

    # remove accents: à -> a, è -> e
    value = unicodedata.normalize("NFKD", value)
    value = "".join(c for c in value if not unicodedata.combining(c))

    # remove spaces and special chars
    value = re.sub(r"[^a-z0-9]", "", value)

    return value


def add_fornitore_ids(fornitori_data: list[dict], db: Session) -> list[dict]:
    fornitori_db = db.exec(select(Fornitore.id, Fornitore.nome_cliente)).all()

    fornitori_map = {}
    for fornitore_id, nome_cliente in fornitori_db:
        nome_normalizzato = normalize_name(nome_cliente)
        fornitori_map[nome_normalizzato] = fornitore_id

    for item in fornitori_data:
        nome_pdf = item.get("Fornitore")
        nome_pdf_normalizzato = normalize_name(nome_pdf)

        ## if not found return error with fornitore name
        fornitore_id = fornitori_map.get(nome_pdf_normalizzato)
        if fornitore_id is None:
            raise HTTPException(
                status_code=400,
                detail=f"Fornitore non trovato: {nome_pdf}"
            )

        item["fornitore_id"] = fornitori_map.get(nome_pdf_normalizzato)

    return fornitori_data


############################################
########### SCHEDE TECHNICHE PROJ PARSING ##
############################################


def build_scheda_tecnica_schema_fornitore(
    fornitore_id: int,
    quantita: int,
    tipo_prodotto_id: int,
    db: Session,
):
    schemas = db.exec(
        select(SchedaTecnicaSchema)
        .where(
            SchedaTecnicaSchema.fornitore_id == fornitore_id,
            SchedaTecnicaSchema.tipo_prodotto_id == tipo_prodotto_id,
        )
        .order_by(SchedaTecnicaSchema.tipo_prodotto_valori_id)
    ).all()

    # print("fornitore_id:", fornitore_id)
    # print("schemas length:", len(schemas))
    # print("tipo_prodotto_id:", tipo_prodotto_id)
    # print("schemas:", schemas)

    if not schemas:
        return []

    tipo_prodotto_ids = list({s.tipo_prodotto_id for s in schemas})
    valori_ids = list({s.tipo_prodotto_valori_id for s in schemas})
    field_type_ids = list({s.field_type_id for s in schemas})

    dropdown_ids = []

    for schema in schemas:
        if schema.tipo_prodotto_dropdown_id:
            dropdown_ids.extend(schema.tipo_prodotto_dropdown_id)

    dropdown_ids = list(set(dropdown_ids))

    tipi_prodotti = db.exec(
        select(TipoProdotto).where(TipoProdotto.id.in_(tipo_prodotto_ids))
    ).all()

    valori = db.exec(
        select(TipoProdottoValori).where(TipoProdottoValori.id.in_(valori_ids))
    ).all()

    field_types = db.exec(
        select(ReactFieldType).where(ReactFieldType.id.in_(field_type_ids))
    ).all()

    dropdowns = []

    if dropdown_ids:
        dropdowns = db.exec(
            select(TipoProdottoValoriDropdown).where(
                TipoProdottoValoriDropdown.id.in_(dropdown_ids)
            )
        ).all()

    tipi_prodotti_map = {tipo.id: tipo.nome for tipo in tipi_prodotti}
    valori_map = {valore.id: valore.nome for valore in valori}
    valori_alias_map = {valore.id: valore.alias for valore in valori}
    field_types_map = {field_type.id: field_type.nome for field_type in field_types}
    dropdowns_map = {dropdown.id: dropdown for dropdown in dropdowns}

    grouped = {}

    for schema in schemas:
        tipo_id = schema.tipo_prodotto_id

        if tipo_id not in grouped:
            grouped[tipo_id] = {
                "tipo_prodotto_id": tipo_id,
                "tipo_prodotto_nome": tipi_prodotti_map.get(tipo_id),
                "quantita": quantita,
                "campi": [],
            }

        options = []

        if schema.tipo_prodotto_dropdown_id:
            for dropdown_id in schema.tipo_prodotto_dropdown_id:
                dropdown = dropdowns_map.get(dropdown_id)

                if dropdown:
                    options.append(
                        {
                            "id": dropdown.id,
                            "label": dropdown.nome,
                        }
                    )

        grouped[tipo_id]["campi"].append(
            {
                "schema_id": schema.id,
                "tipo_prodotto_valori_id": schema.tipo_prodotto_valori_id,
                "tipo_prodotto_valori": valori_map.get(schema.tipo_prodotto_valori_id),
                "tipo_prodotto_valori_alias": valori_alias_map.get(schema.tipo_prodotto_valori_id),
                "field_type_id": schema.field_type_id,
                "field_type": field_types_map.get(schema.field_type_id),
                "options": options,
            }
        )

    return list(grouped.values())

from copy import deepcopy


def copy_avvolgibile_scheda_to_other_fornitori(
    schede_tecniche_result: dict,
    fornitori_data_w_ids: list,
) -> dict:

    avvolgibile_scheda = None

    # Find the existing Avvolgibile scheda
    for fornitore_data in schede_tecniche_result.values():
        value = fornitore_data.get("value")

        if not value:
            continue

        for scheda in value:
            if normalize_design(scheda.get("tipo_prodotto_nome")) == normalize_design(
                "Avvolgibile"
            ):
                avvolgibile_scheda = value
                break

        if avvolgibile_scheda:
            break

    if not avvolgibile_scheda:
        return schede_tecniche_result

    # Map fornitore_id -> Design
    design_by_fornitore = {
        f.get("fornitore_id"): f.get("Design")
        for f in fornitori_data_w_ids
        if f.get("fornitore_id")
    }

    # Copy scheda to fornitori without one
    for fornitore_id, fornitore_data in schede_tecniche_result.items():

        if fornitore_data.get("value") is not None:
            continue

        copied_scheda = deepcopy(avvolgibile_scheda)

        # Keep the product name coming from this fornitore
        design = design_by_fornitore.get(fornitore_id)

        for tipo_prodotto in copied_scheda:

            tipo_prodotto["tipo_prodotto_nome"] = design

            # Reset selected values
            for riferimento in tipo_prodotto.get("riferimenti", []):
                values = riferimento.get("values", {})

                riferimento["values"] = {schema_id: None for schema_id in values}

        fornitore_data["value"] = copied_scheda

    return schede_tecniche_result


def get_schede_tecniche_fornitore(
    progetto_id: int,
    fornitore_id: int,
    db: Session,
):
    schemas = db.exec(
        select(SchedaTecnicaSchema).where(
            SchedaTecnicaSchema.fornitore_id == fornitore_id
        )
    ).all()

    if not schemas:
        return []

    tipo_prodotto_ids = list({schema.tipo_prodotto_id for schema in schemas})
    valori_ids = list({schema.tipo_prodotto_valori_id for schema in schemas})
    field_type_ids = list({schema.field_type_id for schema in schemas})
    schema_ids = [schema.id for schema in schemas]

    dropdown_ids = []

    for schema in schemas:
        if schema.tipo_prodotto_dropdown_id:
            dropdown_ids.extend(schema.tipo_prodotto_dropdown_id)

    dropdown_ids = list(set(dropdown_ids))

    tipi_prodotti = db.exec(
        select(TipoProdotto).where(TipoProdotto.id.in_(tipo_prodotto_ids))
    ).all()

    valori = db.exec(
        select(TipoProdottoValori).where(TipoProdottoValori.id.in_(valori_ids))
    ).all()

    field_types = db.exec(
        select(ReactFieldType).where(ReactFieldType.id.in_(field_type_ids))
    ).all()

    dropdowns = []

    if dropdown_ids:
        dropdowns = db.exec(
            select(TipoProdottoValoriDropdown).where(
                TipoProdottoValoriDropdown.id.in_(dropdown_ids)
            )
        ).all()

    pezzi = db.exec(
        select(SchedaTecnicaPezzo).where(
            SchedaTecnicaPezzo.progetto_id == progetto_id,
            SchedaTecnicaPezzo.scheda_tecnica_schema_id.in_(schema_ids),
        )
    ).all()

    tipi_prodotti_map = {tipo.id: tipo.nome for tipo in tipi_prodotti}
    valori_map = {valore.id: valore.nome for valore in valori}
    field_types_map = {field_type.id: field_type.nome for field_type in field_types}
    dropdowns_map = {dropdown.id: dropdown for dropdown in dropdowns}
    pezzi_map = {pezzo.scheda_tecnica_schema_id: pezzo for pezzo in pezzi}

    grouped = {}

    for schema in schemas:
        tipo_id = schema.tipo_prodotto_id

        if tipo_id not in grouped:
            grouped[tipo_id] = {
                "tipo_prodotto_id": tipo_id,
                "tipo_prodotto_nome": tipi_prodotti_map.get(tipo_id),
                "campi": [],
            }

        field_type = field_types_map.get(schema.field_type_id)

        options = []

        if schema.tipo_prodotto_dropdown_id:
            for dropdown_id in schema.tipo_prodotto_dropdown_id:
                dropdown = dropdowns_map.get(dropdown_id)

                if dropdown:
                    options.append(
                        {
                            "id": dropdown.id,
                            "label": dropdown.nome,
                        }
                    )

        pezzo = pezzi_map.get(schema.id)

        selected_value = None

        if pezzo:
            if field_type == "select":
                selected_value = next(
                    (
                        dropdown_id
                        for dropdown_id in schema.tipo_prodotto_dropdown_id
                        if dropdowns_map.get(dropdown_id)
                        and dropdowns_map[dropdown_id].nome == pezzo.valore
                    ),
                    None,
                )

            elif field_type == "number":
                selected_value = int(pezzo.valore) if pezzo.valore else None

            else:
                selected_value = pezzo.valore

        grouped[tipo_id]["campi"].append(
            {
                "tipo_prodotto_valori_id": schema.tipo_prodotto_valori_id,
                "tipo_prodotto_valori": valori_map.get(schema.tipo_prodotto_valori_id),
                "field_type": field_type,
                "options": options,
                "selected_value": selected_value,
            }
        )

    return list(grouped.values())


# def enrich_schede_with_selected_values(fornitori, schede_tecniche):
#     index = {}

#     for fornitore_id, schede in schede_tecniche.items():
#         for scheda in schede:
#             key = (
#                 str(fornitore_id),
#                 normalize_design(scheda.get("tipo_prodotto_nome")),
#             )

#             index[key] = {
#                 campo["tipo_prodotto_valori_alias"]: campo
#                 for campo in scheda.get("campi", [])
#                 if campo.get("tipo_prodotto_valori_alias")
#             }

#     for item in fornitori:
#         fornitore_id = item.get("fornitore_id")
#         design = normalize_design(item.get("Design"))

#         if not fornitore_id or not design:
#             continue

#         alias_map = index.get((str(fornitore_id), design))
#         if not alias_map:
#             continue

#         for alias, campo in alias_map.items():
#             selected_value = item.get(alias)

#             if selected_value:

#                 selected_option = next(
#                     (
#                         option
#                         for option in campo.get("options", [])
#                         if normalize_option(option["label"]) == normalize_option(selected_value)
#                     ),
#                     None,
#                 )

#                 if selected_option:
#                     campo["selected_option_id"] = selected_option["id"]

#     return schede_tecniche


def enrich_schede_with_selected_values_V2(fornitori, schede_tecniche):
    index = {}

    for fornitore_id, schede in schede_tecniche.items():
        for scheda in schede:
            key = (
                str(fornitore_id),
                normalize_design(scheda.get("tipo_prodotto_nome")),
            )

            index[key] = {
                campo["tipo_prodotto_valori_alias"]: campo
                for campo in scheda.get("campi", [])
                if campo.get("tipo_prodotto_valori_alias")
            }

    for item in fornitori:
        fornitore_id = item.get("fornitore_id")
        design = normalize_design(item.get("Design"))

        if not fornitore_id or not design:
            continue

        alias_map = index.get((str(fornitore_id), design), {})
        quantita = int(item.get("Quantita") or 1)

        for scheda in schede_tecniche.get(fornitore_id, []):
            if normalize_design(scheda.get("tipo_prodotto_nome")) != design:
                continue

            # create all schema ids with empty value
            selected_values = {
                str(campo["schema_id"]): None
                for campo in scheda.get("campi", [])
            }

            # fill only matched values from PDF
            for alias, campo in alias_map.items():
                selected_value = item.get(alias)

                if not selected_value:
                    continue

                selected_option = next(
                    (
                        option
                        for option in campo.get("options", [])
                        if normalize_option(option["label"])
                        == normalize_option(selected_value)
                    ),
                    None,
                )

                if selected_option:
                    schema_id = campo["schema_id"]
                    selected_values[str(schema_id)] = selected_option["id"]

            scheda["riferimenti"] = [
                {
                    "riferimento": f"rif{i}",
                    "values": selected_values.copy(),
                }
                for i in range(1, quantita + 1)
            ]

            for campo in scheda.get("campi", []):
                campo.pop("selected_option_id", None)
                campo.pop("valore", None)

    return schede_tecniche


def parse_contratto_text(
    text_content: str,
    db: Session,
):
    ## Extract cliente info
    cliente_info = extract_cliente_info(text_content, db)

    ## Extract progetto info
    progetto_info = extract_progetto_info(text_content)

    ## Extract Fornitori Data
    fornitori_data = pdf_rules2(text_content)
    fornitori_data_w_ids = add_fornitore_ids(fornitori_data["fornitori"], db)
    # print("fornitori_data_w_ids:", fornitori_data_w_ids)

    ## Build schede tecniche fornitore
    schede_tecniche = {}

    for fornitore in fornitori_data_w_ids:
        fornitore_id = fornitore.get("fornitore_id")
        design = fornitore.get("Design") or ""
        quantita = int(fornitore.get("Quantita") or 1)

        if not fornitore_id:
            continue

        tipo_prodotto_id = (
            1 if normalize_design(design) == normalize_design("Avvolgibile") else 3
        )

        scheda = build_scheda_tecnica_schema_fornitore(
            fornitore_id=fornitore_id,
            quantita=quantita,
            tipo_prodotto_id=tipo_prodotto_id,
            db=db,
        )

        if tipo_prodotto_id == 3:
            for gruppo in scheda:
                gruppo["tipo_prodotto_nome"] = design

        schede_tecniche.setdefault(fornitore_id, []).extend(scheda)

    ## Match selected values from PDF with schede tecniche
    schede_tecnich_sel_value = enrich_schede_with_selected_values_V2(
        fornitori_data_w_ids,
        schede_tecniche,
    )

    schede_tecniche_result = {}

    for fornitore in fornitori_data_w_ids:
        fornitore_id = fornitore.get("fornitore_id")
        fornitore_nome = fornitore.get("Fornitore")

        if not fornitore_id:
            continue

        scheda = schede_tecnich_sel_value.get(
            fornitore_id
        ) or schede_tecnich_sel_value.get(str(fornitore_id))

        schede_tecniche_result[fornitore_id] = {
            "fornitore_id": fornitore_id,
            "fornitore": fornitore_nome,
            "value": scheda if scheda else None,
        }

    result = {
        "Cliente": cliente_info["Cliente"],
        "Progetto": progetto_info["Progetto"],
        "Fornitori": fornitori_data_w_ids,
        "SchedeTecniche": schede_tecniche_result,
    }
    return result


def save_schede_tecniche_logic_gesty(
    progetto_id: int,
    schede_tecniche: dict,
    db: Session,
) -> dict:
    """
    Replaces all SchedaTecnicaPezzo rows for the project
    using the SchedeTecniche object produced by the PDF parser.
    """

    if not isinstance(schede_tecniche, dict):
        return {"created": 0}

    # Delete existing technical-sheet values for this project
    db.exec(
        delete(SchedaTecnicaPezzo).where(SchedaTecnicaPezzo.progetto_id == progetto_id)
    )

    new_rows = []

    for scheda_wrapper in schede_tecniche.values():
        if not isinstance(scheda_wrapper, dict):
            continue

        schede = scheda_wrapper.get("value", [])

        if not isinstance(schede, list):
            continue

        for scheda_index, scheda in enumerate(schede):
            if not isinstance(scheda, dict):
                continue

            tipo_prodotto_nome = scheda.get("tipo_prodotto_nome")

            riferimenti = scheda.get("riferimenti", [])
            if not isinstance(riferimenti, list):
                continue

            for rif in riferimenti:
                if not isinstance(rif, dict):
                    continue

                riferimento = rif.get("riferimento")
                posizione = rif.get("posizione")
                values = rif.get("values", {})

                if not isinstance(values, dict):
                    continue

                for schema_id, valore in values.items():
                    try:
                        schema_id_int = int(schema_id)
                    except (TypeError, ValueError):
                        continue

                    db_pezzo = SchedaTecnicaPezzo(
                        progetto_id=progetto_id,
                        scheda_index=scheda_index,
                        riferimento=riferimento,
                        posizione=posizione,
                        scheda_tecnica_schema_id=schema_id_int,
                        valore=str(valore) if valore is not None else None,
                        tipo_prodotto_nome=tipo_prodotto_nome,
                    )

                    db.add(db_pezzo)
                    new_rows.append(db_pezzo)

    db.commit()

    return {
        "progetto_id": progetto_id,
        "created": len(new_rows),
    }


from datetime import datetime
def create_dati_cantiere(
    db: Session,
    progetto_id: int,
    parsed_results: dict,
) -> DatiCantiere:

    cliente = parsed_results.get("Cliente", {})
    progetto = parsed_results.get("Progetto", {})

    data = progetto.get("data")

    dati_cantiere = DatiCantiere(
        progetto_id=progetto_id,
        # DATI ANAGRAFICI
        numero=progetto.get("numero"),
        data=datetime.strptime(data, "%d/%m/%Y").date() if data else None,
        piva=cliente.get("piva"),
        pec=cliente.get("pec"),
        cap=cliente.get("cap"),
        rag_sociale=cliente.get("nome_cliente"),
        luogo_zona=cliente.get("citta"),
        email=None,
        # DATI TECNICI CANTIERE
        # Not available in parsed_results
    )

    db.add(dati_cantiere)
    db.commit()
    db.refresh(dati_cantiere)

    return dati_cantiere

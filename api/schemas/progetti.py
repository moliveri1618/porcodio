# schemas/progetti.py
from pydantic import BaseModel
from datetime import datetime
from typing import Optional, List

class ProdottoFornitore(BaseModel):
    nome: str
    quantita: int

class FileInfo(BaseModel):
    file_name: str
    folder_path: str
    full_key: str

class FornitoreLinkData(BaseModel):
    fornitore_id: int
    contratti: Optional[List[FileInfo]] = []
    rilievi_misure: Optional[List[FileInfo]] = []
    prodotti_fornitore: Optional[List[ProdottoFornitore]] = []
    note: Optional[str] = None
    importo: Optional[float] = None  # not sent -> existing value is kept


class ProgettiCreate(BaseModel):
    tecnico: str  
    progetto_id : Optional[str] = None
    azienda: Optional[str] = None 
    centro_di_costo: Optional[str] = None
    stato: str
    commerciale: Optional[str] = None
    data_creazione: datetime
    importo: float
    importo_parz: Optional[float] = None
    note: Optional[str] = None 
    data_cambiamento_stato: Optional[datetime] = None
    data_primo_pagamento: Optional[datetime] = None
    data_rilievo_misure: Optional[datetime] = None
    taglia_progetto: Optional[str] = ""
    note_taglia: Optional[str] = ""
    cliente_id: int
    fornitori: List[FornitoreLinkData]  
    status_percent: Optional[float] = None
    upload_id: Optional[str] = None
    upload_id_progetto_files: Optional[str] = None
    contratti_extra: Optional[str] = None
    new_api: Optional[bool] = False


class FornitoreInProgetto(BaseModel):
    id: int
    nome_cliente: str
    citta: str
    indirizzo: str
    numero_tel: str
    sito: str

class ProgettiRead(ProgettiCreate):
    id: int
    status_percent: Optional[int] = None
    fornitori: Optional[List[FornitoreInProgetto]] = None  


class ProgettoSplitRequest(BaseModel):
    # fornitori moved from the original project to the new one
    fornitore_ids: List[int]


class ProgettiUpdate(BaseModel):
    tecnico: Optional[str] = None
    progetto_id : Optional[str] = None
    azienda: Optional[str] = None 
    centro_di_costo: Optional[str] = None
    stato: Optional[str] = None
    commerciale: Optional[str] = None
    data_creazione: Optional[datetime] = None
    data_cambiamento_stato: Optional[datetime] = None
    data_primo_pagamento: Optional[datetime] = None
    data_rilievo_misure: Optional[datetime] = None
    taglia_progetto: Optional[str] = ""
    note_taglia: Optional[str] = ""
    importo: Optional[float] = None
    importo_parz: Optional[float] = None
    note: Optional[str] = None 
    status_percent: Optional[float] = None
    cliente_id: Optional[int] = None
    fornitori: Optional[List[FornitoreLinkData]] = None
    upload_id: Optional[str] = None
    upload_id_progetto_files: Optional[str] = None
    contratti_extra: Optional[str] = None
    new_api: Optional[bool] = None

"""Ce qu'un agent peut rendre. Tout ce qui ne respecte pas ces formats est refusé avec une explication."""
import datetime
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

DELAI_ANS = 75                      # état civil et recensements : rien de plus récent n'est accepté
Texte = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
Long = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]
Date = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^(\d{4}(-\d{2}(-\d{2})?)?)?$")]
Url = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500, pattern=r"^(https://\S+)?$")]


def annee_limite():
    return datetime.date.today().year - DELAI_ANS


class Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Personne(Base):
    ref: Annotated[str, StringConstraints(pattern=r"^p\d{1,3}$")] = Field(description="p1, p2... unique dans l'enregistrement")
    line: Texte = Field("", description="Numéro de ligne écrit dans le recensement, sinon « absent »")
    role: Texte = Field("", description="Rôle : enfant, père, mère, époux, témoin, chef de ménage, domestique...")
    mention: Texte = Field("", description="Mots exacts du registre pour ce rôle, ex. « nourrisson », « servante de ferme »")
    surname: Texte = ""
    given: Texte = ""
    sex: Literal["M", "F", ""] = ""
    age: Texte = Field("", description="Comme écrit, en chiffres : « 18 », « 8 mois »")
    birth_date: Date = ""
    birth_place: Texte = ""
    occupation: Texte = ""
    residence: Texte = ""
    deceased: bool = False
    uncertain: list[Texte] = Field(default_factory=list, max_length=12, description="Noms des champs douteux")


class Relation(Base):
    a: str
    type: Literal["child_of", "spouse_of", "sibling_of", "stepchild_of", "other_kin_of", "servant_of"]
    b: str
    wording: Texte = Field("", description="Mots exacts du registre")


class Enregistrement(Base):
    type: Literal["birth", "baptism", "marriage", "banns", "death", "burial", "household", "index", "other"]
    number: Texte = Field("", description="Numéro d'acte, sinon « absent »")
    side: Literal["gauche", "droite", ""] = Field("", description="Côté de la double page")
    page: Texte = Field("", description="Numéro de page ou de folio écrit sur le registre, sinon « absent »")
    house: Texte = Field("", description="Recensement : numéro de maison, sinon « absent »")
    household: Texte = Field("", description="Recensement : numéro de ménage, sinon « absent »")
    street: Texte = Field("", description="Recensement : rue, hameau ou section")
    date: Date = Field("", description="AAAA-MM-JJ, AAAA-MM ou AAAA")
    place: Texte = ""
    margin_notes: Long = ""
    uncertain: list[Texte] = Field(default_factory=list, max_length=12, description="Champs douteux de l'acte ou du ménage, ex. « house »")
    continues_next_view: bool = False
    starts_previous_view: bool = False
    persons: list[Personne] = Field(default_factory=list, max_length=400)
    relations: list[Relation] = Field(default_factory=list, max_length=800,
                                      description="« a child_of b » : a est l'enfant de b. Seulement ce que le registre écrit.")

    @model_validator(mode="after")
    def coherent(self):
        refs = [p.ref for p in self.persons]
        if len(set(refs)) != len(refs):
            raise ValueError("deux personnes portent la même ref dans un enregistrement")
        for r in self.relations:
            if r.a not in refs or r.b not in refs or r.a == r.b:
                raise ValueError(f"relation {r.a} {r.type} {r.b} : ref inconnue ou identique")
        if self.date and int(self.date[:4]) > annee_limite():
            raise ValueError(f"enregistrement daté de {self.date[:4]} : trop récent, rien après {annee_limite()}")
        return self


class Vue(Base):
    view: int = Field(ge=1, description="Numéro de la vue dans la visionneuse des archives")
    page_url: Url = Field("", description="Lien direct vers cette vue, obligatoire : il doit ouvrir la bonne image sans recherche")
    state: Literal["lue", "vide", "illisible"] = "lue"
    records: list[Enregistrement] = Field(default_factory=list, max_length=200)

    @model_validator(mode="after")
    def coherent(self):
        if self.state == "lue" and not self.records:
            raise ValueError(f"vue {self.view} : aucune ligne. Mettez state « vide » ou « illisible » si c'est le cas.")
        return self


class Lecture(Base):
    """Transcription d'un lot : une entrée par vue."""
    views: list[Vue] = Field(min_length=1, max_length=50)


class Registre(Base):
    url: Url = Field(description="Lien permanent du registre, sans la partie propre à une vue", min_length=9)
    kind: Literal["census", "civil", "parish", "index"] = Field(
        description="census = recensement, civil = état civil, parish = paroissial, index = tables décennales")
    title: Texte = Field(min_length=1)
    year_from: int = Field(ge=1400, le=2000)
    year_to: int = Field(ge=1400, le=2000)
    n_views: int = Field(ge=1, le=5000, description="Nombre de vues affiché par la visionneuse")
    credit: Texte = Field("", description="Mention de source : service d'archives, commune, cote")

    @field_validator("url")
    @classmethod
    def propre(cls, u):
        # lien ark des Archives du Calvados : on retire l'identifiant de vue, propre à chaque page
        return re.sub(r"(/ark:/\d+/[^/?#]+)[/?#].*$", r"\1", u).rstrip("/")

    @model_validator(mode="after")
    def dates(self):
        if self.year_from > self.year_to:
            raise ValueError("year_from est après year_to")
        if self.year_from > annee_limite():
            raise ValueError(f"registre trop récent : rien après {annee_limite()}")
        return self


class Inventaire(Base):
    """Liste complète des registres numérisés d'une commune."""
    registers: list[Registre] = Field(min_length=1, max_length=300)

    @model_validator(mode="after")
    def uniques(self):
        urls = [r.url for r in self.registers]
        if len(set(urls)) != len(urls):
            raise ValueError("le même registre figure deux fois")
        return self


class Decision(Base):
    difference: int = Field(description="Numéro du désaccord")
    choice: Literal["a", "b", "autre", "illisible"]
    value: Long = Field("", description="Seulement pour « autre » : ce que vous lisez sur l'image")


CHAMPS_FICHE = ("date", "number", "house", "household", "street")


class Relire(Base):
    mention: int = Field(description="Numéro de la mention à relire")
    champ: Literal["surname", "given", "age", "birth_date", "birth_place", "occupation", "residence", "mention", "line",
                   "date", "number", "house", "household", "street"]
    question: Texte = Field(min_length=5, description="Ce qu'il faut regarder. N'écrivez pas la valeur actuelle : la relecture se fait en aveugle.")


class DecisionLien(Base):
    lien: int
    verdict: Literal["meme", "different", "indecidable", "relire"]
    raison: Texte = Field(min_length=5, description="Les faits qui décident, en une ou deux phrases")
    relire: Relire | None = Field(None, description="Seulement avec « relire »")

    @model_validator(mode="after")
    def coherent(self):
        if (self.verdict == "relire") != (self.relire is not None):
            raise ValueError(f"lien {self.lien} : « relire » se remplit avec le verdict « relire », et seulement avec lui")
        return self

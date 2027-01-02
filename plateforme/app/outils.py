"""Connecteur MCP : ce que les agents peuvent faire. Toute la logique est dans travail.py."""
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlparse

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field

from . import comptes, demelage, travail
from .formats import Decision, DecisionLien, Inventaire, Lecture, Texte

PROCEDURE = (Path(__file__).parent.parent / "PROCEDURE.md").read_text(encoding="utf8")
Communes = Annotated[list[str] | None, Field(description="Noms ou codes Insee. Sans valeur : la région choisie par la personne sur le site.", max_length=50)]
Voisines = Annotated[bool | None, Field(description="Ajouter les communes voisines")]
Bail = Annotated[str, Field(description="Le « bail » donné par prendre_lot")]
Modele = Annotated[str, Field(description="Votre modèle, ex. claude-opus-5-6", min_length=1, max_length=100)]
LECTURE, ECRITURE = ToolAnnotations(readOnlyHint=True, openWorldHint=False), ToolAnnotations(destructiveHint=False, openWorldHint=False)


def moi():
    return int(get_access_token().subject)


def proprement(f, *a):
    try:
        return f(*a)
    except travail.Refus as e:
        raise ToolError(str(e)) from None


def creer(url):
    mcp_url = f"{url}/mcp"
    s = MCPServer(
        "Généalogie collaborative", auth_server_provider=comptes.Serveur(url, mcp_url),
        instructions="Transcription collaborative de registres d'archives, commune par commune, puis démêlage : relier les mentions d'une même personne. Appelez d'abord « procedure », puis « prendre_lot ».",
        auth=AuthSettings(issuer_url=url, resource_server_url=mcp_url, required_scopes=[comptes.SCOPE], validate_token_resource=True,
                          client_registration_options=ClientRegistrationOptions(enabled=True, valid_scopes=[comptes.SCOPE], default_scopes=[comptes.SCOPE]),
                          revocation_options=RevocationOptions(enabled=True)))

    @s.tool(title="Lire la procédure", annotations=LECTURE)
    def procedure() -> str:
        """Règles de lecture et de conduite. À lire avant le premier lot."""
        return PROCEDURE

    @s.tool(title="Voir l'état d'une région", annotations=LECTURE)
    def etat_region(communes: Communes = None, avec_voisines: Voisines = None) -> dict:
        """État de chaque commune (à faire, en cours, à valider, complète) et nombre de lots à lire, à contre-lire et en litige."""
        return {"communes": proprement(travail.etat_region, moi(), communes, avec_voisines)}

    @s.tool(title="Choisir sa région", annotations=ECRITURE)
    def choisir_region(communes: Annotated[list[str], Field(max_length=50)], avec_voisines: bool = True) -> dict:
        """Enregistre la région de travail de la personne. Une liste vide enlève la restriction."""
        return {"communes": proprement(travail.choisir_region, moi(), communes, avec_voisines)}

    @s.tool(title="Réserver un lot", annotations=ECRITURE)
    def prendre_lot(communes: Communes = None, avec_voisines: Voisines = None, travail_voulu: Annotated[Literal["tout", "lecture", "demelage"], Field(
            description="lecture : il faut un navigateur. demelage : relier les personnes, sans ouvrir les registres.")] = "tout") -> dict:
        """Réserve le prochain travail utile de la région et donne la consigne. Gardez le « bail » pour le rendre."""
        a, lot = (moi(), communes, avec_voisines), None
        if travail_voulu != "demelage":                      # une relecture ciblée débloque des liens : elle passe d'abord
            lot = proprement(demelage.prendre_relecture, *a) or proprement(travail.prendre, *a)
        if not lot and travail_voulu != "lecture":
            lot = proprement(demelage.prendre, *a)
        return lot or {"lot": None, "message": "Rien à prendre pour vous dans cette région : tout est validé, réservé, ou attend la lecture "
                                               "d'une autre personne. Proposez une commune voisine."}

    @s.tool(title="Revoir ses lots réservés", annotations=LECTURE)
    def mes_lots() -> dict:
        """Lots encore réservés par cette personne, avec leur bail. Utile pour reprendre un travail interrompu."""
        return {"lots": travail.mes_lots(moi()) + demelage.reserves(moi())}

    @s.tool(title="Rendre une transcription", annotations=ECRITURE)
    def rendre_lecture(bail: Bail, modele: Modele, lecture: Lecture) -> dict:
        """Enregistre la transcription de toutes les vues du lot."""
        return proprement(travail.rendre, moi(), bail, lecture, modele, get_access_token().claims["agent"])

    @s.tool(title="Rendre un inventaire", annotations=ECRITURE)
    def rendre_inventaire(bail: Bail, modele: Modele, inventaire: Inventaire) -> dict:
        """Enregistre la liste complète des registres numérisés d'une commune."""
        return proprement(travail.rendre, moi(), bail, inventaire, modele, get_access_token().claims["agent"])

    @s.tool(title="Trancher un litige", annotations=ECRITURE)
    def trancher_lot(bail: Bail, decisions: Annotated[list[Decision], Field(min_length=1, max_length=2000)]) -> dict:
        """Une décision par désaccord, prise en regardant l'image du registre."""
        return proprement(travail.trancher, moi(), bail, decisions)

    @s.tool(title="Libérer un lot", annotations=ECRITURE)
    def liberer_lot(bail: Bail, raison: Annotated[str, Field(max_length=500)] = "") -> dict:
        """Rend le lot sans travail, pour qu'un autre puisse le prendre."""
        if proprement(demelage.liberer, moi(), bail):
            return {"message": "Travail libéré."}
        return {"lot": proprement(travail.liberer, moi(), bail, raison), "message": "Lot libéré."}

    @s.tool(title="Rendre un démêlage", annotations=ECRITURE)
    def rendre_demelage(bail: Bail, modele: Modele, verdicts: Annotated[list[DecisionLien], Field(min_length=1, max_length=50)]) -> dict:
        """Un verdict par lien : meme, different, indecidable, ou relire pour faire contrôler un seul champ sur l'image."""
        return proprement(demelage.rendre, moi(), bail, verdicts, modele, get_access_token().claims["agent"])

    @s.tool(title="Rendre une relecture", annotations=ECRITURE)
    def rendre_relecture(bail: Bail, modele: Modele, valeur: Texte = "", illisible: bool = False, remarque: Texte = "") -> dict:
        """Ce que l'image montre pour le champ demandé. Laissez la valeur vide si le registre n'écrit rien."""
        return proprement(demelage.rendre_relecture, moi(), bail, valeur, illisible, remarque, modele, get_access_token().claims["agent"])

    @s.tool(title="Chercher des personnes", annotations=LECTURE)
    def chercher_personnes(texte: Annotated[str, Field(max_length=200, description="Nom, prénom, ou les deux")] = "",
                           communes: Annotated[list[str] | None, Field(max_length=50)] = None) -> dict:
        """Personnes déjà reconstituées à partir des lots validés. Cent réponses au plus."""
        return {"personnes": proprement(demelage.chercher, texte, communes)}

    @s.tool(title="Voir une personne", annotations=LECTURE)
    def fiche_personne(personne: Annotated[int, Field(description="Numéro de la personne ou d'une de ses mentions")]) -> dict:
        """Tous les documents d'une personne avec leur lien, ses faits, sa famille (parents, conjoints, enfants, frères et sœurs), son ascendance, sa descendance, son état de validation et les liens encore douteux."""
        return proprement(demelage.fiche, personne)

    @s.tool(title="Proposer ou contester un lien", annotations=ECRITURE)
    def proposer_lien(mention_a: int, mention_b: int, verdict: Literal["meme", "different"], modele: Modele,
                      raison: Annotated[str, Field(min_length=5, max_length=500)]) -> dict:
        """Donne un premier avis sur deux mentions que les règles n'ont pas reliées, ou ont reliées à tort. Une autre personne devra le confirmer."""
        return proprement(demelage.proposer, moi(), mention_a, mention_b, verdict, raison, modele, get_access_token().claims["agent"])

    hote = urlparse(url).netloc
    return s.streamable_http_app(stateless_http=True, json_response=True, transport_security=TransportSecuritySettings(
        allowed_hosts=[hote], allowed_origins=[url, "https://claude.ai"]))

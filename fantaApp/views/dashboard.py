from collections import defaultdict

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Count, Exists, Max, OuterRef, Sum
from django.shortcuts import render, redirect, get_object_or_404
from ..forms import creations
from ..models import (
    League,
    ChampionshipManager,
    ChampionshipPlayer,
    Championship,
    Race,
    Weekend,
    PlayerQualifyingChoice,
    PlayerQualifyingMultiChoice,
    PlayerQualifyingResult,
    PlayerSprintQualifyingChoice,
    PlayerRaceChoice,
    PlayerRaceResult,
    RaceStartingGrid,
)
from ..services import player_choices as pc
from ..services import costs
from ..services import helper
from ..services import rules
from ..services import standings
from .all_choices.links import weekend_page_links
from .invites import build_invite_url
from .rulebook import SHOOTOUT_POSITIONS
from .weekend_teams import use_weekend_teams, weekend_teams
from .championship.access import championship_visible


@login_required
def user_dashboard(request):
    """I miei campionati: quelli in cui si gioca e, a parte, quelli che si gestiscono
    senza giocare (#62). Un campionato in cui si gioca e si è manager compare una
    volta sola, con il badge Manager. Query costanti, qualunque sia il numero di
    campionati. Il form «Crea campionato» sta in un pop-up della pagina (#157)."""
    return _render_user_dashboard(
        request,
        creations.ChampionshipForm(user=request.user),
        creations.LeagueFormSet(),
    )


def _render_user_dashboard(request, create_form, create_formset, open_dialog=False):
    """Disegna I miei campionati. Con open_dialog il pop-up «Crea campionato»
    arriva già aperto: serve a create_championship per mostrarvi gli errori."""
    user = request.user

    championship = (
        ChampionshipPlayer.objects.filter(user=user)
        .select_related("championship", "league")
        .annotate(
            is_manager=Exists(
                ChampionshipManager.objects.filter(
                    user=user, championship_id=OuterRef("championship_id")
                )
            )
        )
        .order_by("championship__active", "-championship__year")
    )
    managed_championships = (
        Championship.objects.filter(managers__user=user)
        .exclude(participants__user=user)
        .annotate(
            leagues_count=Count("leagues", distinct=True),
            players_count=Count("participants", distinct=True),
        )
        .order_by("-active", "-year", "name")
    )

    context = {
        "user": user,
        "championship": championship,
        "managed_championships": managed_championships,
        "is_admin": user.is_superuser,
        "is_staff": user.is_staff,
        "is_premium": user.is_premium,
        "create_form": create_form,
        "create_formset": create_formset,
        "open_create_dialog": open_dialog,
    }
    return render(request, "fantaApp/user_dashboard.html", context)


@login_required
def create_championship(request):
    if request.method == "POST":
        form = creations.ChampionshipForm(request.POST, user=request.user)
        formset = creations.LeagueFormSet(request.POST)
        if form.is_valid() and formset.is_valid():
            # Campionato, leghe, manager e iscrizione nascono insieme: senza
            # transazione un errore a metà lascerebbe un campionato senza leghe,
            # che il clean() del modello considera non valido.
            with transaction.atomic():
                championship = form.save()

                leagues = formset.save(commit=False)
                for league in leagues:
                    league.championship = championship
                    league.save()
                # If the user did not specify any league, create a default one
                if not leagues:
                    leagues = [
                        League.objects.create(
                            championship=championship, name="Lega Unica"
                        )
                    ]

                ChampionshipManager.objects.get_or_create(
                    user=request.user, championship=championship
                )

                # Manager e giocatore restano ruoli distinti: si diventa
                # giocatori solo spuntando la casella nel form.
                if form.cleaned_data["join_as_player"]:
                    index = form.cleaned_data.get("player_league_index") or 0
                    if not 0 <= index < len(leagues):
                        index = 0
                    ChampionshipPlayer.objects.create(
                        user=request.user,
                        championship=championship,
                        league=leagues[index],
                        player_name=form.cleaned_data["player_name"],
                    )

            messages.success(request, f"Campionato «{championship.name}» creato.")
            # Si atterra sulla sezione Info: è lì che sta il link d'invito.
            return redirect("championship_info", championship_id=championship.id)
        # Inviato dal pop-up di I miei campionati (#157): gli errori si mostrano
        # lì, col pop-up riaperto, invece che nella pagina del form.
        if request.POST.get("from_dialog"):
            return _render_user_dashboard(request, form, formset, open_dialog=True)
    else:
        form = creations.ChampionshipForm(user=request.user)
        formset = creations.LeagueFormSet()

    return render(
        request, "fantaApp/create_championship.html", {"form": form, "formset": formset}
    )


# ───────────────────────────────────────────────────────────────────────────────
#  Sezioni della dashboard campionato
# ───────────────────────────────────────────────────────────────────────────────
# Navigazione a due livelli: gruppo (tab principale) → sezioni (sotto-tab).
# È l'unico posto dove la struttura è descritta: il template la legge da qui,
# quindi aggiungere una sezione resta una voce sola più view e URL.
# Si entra da Gioca (#155). Ogni tab apre la prima sezione del suo gruppo, tranne
# Classifiche: Lega per chi gioca, Generale per gli altri (vedi _nav_context).
CHAMPIONSHIP_NAV = (
    {
        "group": "play",
        "label": "Gioca",
        "managers_only": False,
        "sections": (
            {
                "section": "next_weekend",
                "label": "Prossimo weekend",
                "url_name": "championship_next_weekend",
            },
            {
                "section": "my_choices",
                "label": "Le mie scelte",
                "url_name": "championship_my_choices",
            },
            {
                "section": "calendar",
                "label": "Calendario gare",
                "url_name": "championship_calendar",
            },
        ),
    },
    {
        "group": "standings",
        "label": "Classifiche",
        "managers_only": False,
        "sections": (
            {
                "section": "standings_league",
                "label": "Lega",
                "url_name": "championship_league_standings",
            },
            {
                "section": "standings_general",
                "label": "Generale",
                "url_name": "championship_general_standings",
            },
            {
                "section": "standings_qualifying",
                "label": "Qualifiche",
                "url_name": "championship_qualifying_standings",
            },
            {
                "section": "standings_sprint",
                "label": "Sprint",
                "url_name": "championship_sprint_standings",
            },
        ),
    },
    {
        "group": "info",
        "label": "Info",
        "managers_only": False,
        "sections": (
            {"section": "info", "label": "Info", "url_name": "championship_info"},
        ),
    },
    {
        "group": "manage",
        "label": "Gestione",
        "managers_only": True,
        "sections": (
            {
                "section": "manage_players",
                "label": "Giocatori",
                "url_name": "championship_manage_players",
            },
        ),
    },
    {
        "group": "leave",
        "label": "Disiscrizione",
        "managers_only": False,
        # Solo per chi gioca e non è manager: un manager non può disiscriversi (#160).
        "non_manager_players_only": True,
        "sections": (
            {
                "section": "leave",
                "label": "Disiscrizione",
                "url_name": "championship_leave",
            },
        ),
    },
)


def _nav_context(active_section, is_manager=False, is_player=False):
    """Gruppo attivo e relativi sotto-tab (nessuno se il gruppo ha una sola sezione).
    Se l'utente non è manager, le sezioni «managers_only» non compaiono.
    «link» è la pagina aperta dalla tab: la prima sezione del gruppo, ma per
    Classifiche la Generale a chi non gioca, che in Lega non avrebbe niente."""
    groups = []
    for group in CHAMPIONSHIP_NAV:
        if group["managers_only"] and not is_manager:
            continue
        if group.get("non_manager_players_only") and (is_manager or not is_player):
            continue
        link = group["sections"][0]["url_name"]
        if group["group"] == "standings" and not is_player:
            link = "championship_general_standings"
        groups.append({**group, "link": link})
    
    active_group = next(
        (
            group
            for group in groups
            if any(
                section["section"] == active_section for section in group["sections"]
            )
        ),
        groups[0],
    )

    return {
        "nav_groups": groups,
        "active_group": active_group["group"],
        "active_group_label": active_group["label"],
        "nav_subsections": active_group["sections"]
        if len(active_group["sections"]) > 1
        else (),
    }


def _section_context(request, championship_id, active_section):
    """
    Contesto comune a tutte le sezioni: campionato, giocatore corrente (None se
    l'utente non è iscritto), sezione attiva e navigazione.

    Sulla tab Gioca c'è un contatore delle scelte ancora da fare nel prossimo
    weekend, lo stesso numero di «Prossimo weekend», che serve quando si è nelle
    altre tab. Per calcolarlo servono i weekend aperti, che restano nel contesto
    per la pagina «Prossimo weekend».
    """
    championship = get_object_or_404(Championship, pk=championship_id)

    current_championship_player = (
        ChampionshipPlayer.objects.filter(user=request.user, championship=championship)
        .select_related("league")
        .first()
    )
    open_weekends, pending_count = _open_weekends(
        championship, current_championship_player
    )
    
    is_manager = helper.is_championship_manager(request.user, championship)
    
    context = {
        "championship": championship,
        "current_championship_player": current_championship_player,
        "is_manager": is_manager,
        "active_section": active_section,
        "open_weekends": open_weekends,
        "pending_count": pending_count,
        "play_pending": (
            open_weekends[0]["pending"]
            if current_championship_player and open_weekends
            else 0
        ),
    }
    context.update(
        _nav_context(
            active_section,
            is_manager=is_manager,
            is_player=current_championship_player is not None,
        )
    )
    return championship, current_championship_player, context


def _credits_context(current_championship_player):
    """Crediti del giocatore: disponibili, prenotati su gare future, spendibili ora."""
    if current_championship_player is None:
        return {"reserved_credit": 0, "spendable_credit": 0}
    return {
        "reserved_credit": costs.get_player_reserved_credit(
            player=current_championship_player
        ),
        # The real balance, without the last outbrake margin (#341)
        "spendable_credit": max(
            costs.get_player_balance(player=current_championship_player), 0
        ),
        # Badge «Ultima staccata usata» o riga «disponibile» (#342)
        "last_outbrake_used": costs.has_used_last_outbrake(
            player=current_championship_player
        ),
    }


def _race_lock_reason(player, race):
    """
    Perché il giocatore non può più scegliere i piloti di `race` (#342), "" se
    può. La regola è del servizio (#341) e vale solo per le gare: le qualifiche
    restano aperte.
    """
    if player is None or costs.can_player_choose(player=player, race=race):
        return ""
    if costs.has_used_last_outbrake(player=player, race=race):
        return "ultima staccata già usata e fantamilioni a zero o sotto"
    return f"sotto −{-rules.MIN_CREDIT} fantamilioni"


def _mark_race_locks(player, sessions, cache=None):
    """
    Aggiunge locked_reason alle sessioni (#342): il motivo per cui una gara non
    ancora partita non si può più scegliere, "" altrimenti. Una gara senza
    scelta del giocatore non ha prenotazioni da escludere, quindi il motivo è
    lo stesso per tutte: si calcola una volta e `cache` lo tiene tra i weekend.
    Una gara già scelta si controlla da sola.
    """
    cache = {} if cache is None else cache
    for session in sessions:
        session["locked_reason"] = ""
        if player is None or session["entity"] != "race" or session["has_started"]:
            continue
        race = session["event"]
        if session["has_choice"]:
            session["locked_reason"] = _race_lock_reason(player, race)
        else:
            if "no_choice" not in cache:
                cache["no_choice"] = _race_lock_reason(player, race)
            session["locked_reason"] = cache["no_choice"]


# ───────────────────────────────────────────────────────────────────────────────
#  Classifiche
# ───────────────────────────────────────────────────────────────────────────────
def _number(value, decimals=0):
    """Valore pronto da stampare in tabella: '—' quando il dato non c'è."""
    if value is None:
        return "—"
    return f"{value:.{decimals}f}"


def _render_standings(
    request,
    context,
    *,
    title,
    subtitle,
    groups,
    rows,
    show_league_column=False,
    legend=(),
    empty_message=None,
):
    """
    Rende una qualsiasi delle quattro classifiche con lo stesso template.

    'groups' descrive le colonne (etichetta di gruppo + colonne), 'rows' porta
    per ogni giocatore i valori già formattati: così la tabella resta una sola
    e ogni classifica decide solo cosa mostrarci dentro.
    """
    context.update(
        {
            "standings_title": title,
            "standings_subtitle": subtitle,
            "standings_groups": groups,
            "standings_rows": rows,
            "show_league_column": show_league_column,
            # colspan della riga "nessun dato": # + Giocatore (+ Lega) + le colonne
            "standings_colspan": (
                sum(len(group["columns"]) for group in groups)
                + (3 if show_league_column else 2)
            ),
            "standings_legend": legend,
            "standings_empty_message": empty_message or "Nessun partecipante iscritto.",
        }
    )
    return render(request, "fantaApp/championship_standings.html", context)


# ── Classifiche generale e di lega ─────────────────────────────────────────────
def _season_standings_rows(championship, players):
    """
    Righe della classifica generale o di lega, nell'ordine del regolamento
    (punti e spareggi E.2, #168): ordine e statistiche vengono dal servizio,
    qui si formattano solo i valori. Il costo non cresce col numero di giocatori.
    """

    # Gare della stagione: quante in totale (proiezione) e quante ancora da correre
    # (budget residuo per gara). select_related evita una query per gara in event_start().
    races = list(
        Race.objects.filter(
            weekend__season=championship.year, weekend__deleted_at__isnull=True
        ).select_related("weekend")
    )
    total_races = len(races)
    remaining_races = sum(1 for race in races if not helper._event_has_started(race))

    rows = []
    for player, stats in standings.rank_season_players(players):
        races_scored = stats["races_scored"]
        spent = stats["spent"]
        projection = (
            player.total_score / races_scored * total_races if races_scored else None
        )
        rows.append(
            {
                "player": player,
                # Badge accanto al nome (#342): legge il campo, nessuna query
                "last_outbrake_used": costs.has_used_last_outbrake(player=player),
                "values": {
                    "points": _number(player.total_score),
                    "projection": _number(projection),
                    "qualifying_points": _number(stats["qualifying_points"]),
                    "credit_left": _number(player.available_credit),
                    "spent": _number(spent),
                    "avg_spent": _number(
                        spent / races_scored if races_scored else None
                    ),
                    "budget_per_race": _number(
                        player.available_credit / remaining_races
                        if remaining_races
                        else None
                    ),
                    "magate": _number(stats["magate"]),
                    "sucate": _number(stats["sucate"]),
                },
            }
        )
    return rows, total_races, remaining_races


_SEASON_STANDINGS_GROUPS = (
    {
        "label": "Punti",
        "columns": (
            {"label": "Fatti", "key": "points", "kind": "num", "emphasis": True},
            {"label": "Proiezione", "key": "projection", "kind": "soft"},
            # Primo spareggio (E.2, #168): in vista per capire l'ordine
            {"label": "Qualifica ∂", "key": "qualifying_points", "kind": "num"},
        ),
    },
    {
        "label": "Fantamilioni",
        "columns": (
            {"label": "Rimasti", "key": "credit_left", "kind": "num"},
            {"label": "Spesi", "key": "spent", "kind": "num"},
            {"label": "Media spesa", "key": "avg_spent", "kind": "soft"},
            {"label": "Budget/gara", "key": "budget_per_race", "kind": "soft"},
        ),
    },
    {
        "label": "Gare",
        "columns": (
            {"label": "Magate", "key": "magate", "kind": "num", "tone": "ok"},
            {"label": "Sucate", "key": "sucate", "kind": "num", "tone": "accent"},
        ),
    },
)


def _season_standings_legend(total_races, remaining_races):
    # Singolare e plurale per intero (#101): «le 1 gare» non si scrive.
    if total_races == 1:
        projection = "Punti attuali rapportati all'unica gara della stagione."
    else:
        projection = f"Punti attuali rapportati alle {total_races} gare della stagione, sul ritmo tenuto finora."
    if remaining_races > 1:
        budget = (
            f"Fantamilioni rimasti diviso le {remaining_races} gare ancora da correre. "
            "Non tiene conto delle prenotazioni già fatte."
        )
    elif remaining_races == 1:
        budget = (
            "Fantamilioni rimasti per l'unica gara ancora da correre. "
            "Non tiene conto delle prenotazioni già fatte."
        )
    else:
        budget = "Non disponibile: non ci sono più gare da correre in questa stagione."
    return (
        {"term": "Proiezione", "description": projection},
        {
            "term": "Media spesa",
            "description": "Fantamilioni spesi diviso le gare già disputate dal giocatore.",
        },
        {"term": "Budget/gara", "description": budget},
        {
            "term": "Magate e sucate",
            "description": (
                f"Magata: Gran Premio da {rules.MAGATA_POINTS} punti o più. "
                f"Sucata: Gran Premio da {rules.SUCATA_POINTS} punti o meno. "
                "Le Sprint non contano."
            ),
        },
        {
            "term": "Qualifica ∂",
            "description": (
                "Punti qualifica della stagione. Non entrano nei punti fatti: hanno una "
                "classifica loro, nella scheda Qualifiche, e qui sono il primo spareggio."
            ),
        },
        {
            "term": "A parità di punti",
            "description": (
                "Passa avanti chi ha più punti qualifica, poi chi ha meno sucate, poi chi ha "
                "più magate, poi chi ha più fantamilioni rimasti e infine chi si è iscritto prima."
            ),
        },
    )


@login_required
@championship_visible
def championship_general_standings(request, championship_id):
    """Classifica generale: tutti i giocatori del campionato, tutte le leghe."""
    championship, current_championship_player, context = _section_context(
        request, championship_id, "standings_general"
    )

    players = (
        ChampionshipPlayer.objects.filter(championship=championship)
        .select_related("league")
    )

    rows, total_races, remaining_races = _season_standings_rows(championship, players)
    return _render_standings(
        request,
        context,
        title="Classifica generale",
        subtitle="Tutte le leghe del campionato",
        groups=_SEASON_STANDINGS_GROUPS,
        rows=rows,
        show_league_column=True,
        legend=_season_standings_legend(total_races, remaining_races),
    )


@login_required
@championship_visible
def championship_league_standings(request, championship_id):
    """Classifica della sola lega in cui gioca l'utente."""
    championship, current_championship_player, context = _section_context(
        request, championship_id, "standings_league"
    )

    players = ChampionshipPlayer.objects.none()
    if current_championship_player:
        players = (
            ChampionshipPlayer.objects.filter(
                championship=championship,
                league=current_championship_player.league,
            )
            .select_related("league")
        )

    rows, total_races, remaining_races = _season_standings_rows(championship, players)
    return _render_standings(
        request,
        context,
        title=(
            f"Classifica — {current_championship_player.league.name}"
            if current_championship_player
            else "Classifica di lega"
        ),
        subtitle="Solo i giocatori della tua lega",
        groups=_SEASON_STANDINGS_GROUPS,
        rows=rows,
        legend=_season_standings_legend(total_races, remaining_races),
        empty_message=(
            "Nessun partecipante iscritto."
            if current_championship_player
            else "Non sei iscritto a questo campionato, quindi non hai una lega di cui vedere la classifica."
        ),
    )


# ── Classifica qualifiche ──────────────────────────────────────────────────────
def _qualifying_points_by_player(championship):
    """
    Season qualifying points by player, from the saved ∂ (#166): one query.

    Returns {player_id: {"points": int, "played": int, "best": int}}, where
    'played' counts the qualifyings with a choice and results.
    """
    return {
        row["player_id"]: row
        for row in PlayerQualifyingResult.objects.filter(
            player__championship=championship
        )
        .values("player_id")
        .annotate(
            points=Sum("qualifying_points"),
            played=Count("id"),
            best=Max("qualifying_points"),
        )
    }


@login_required
@championship_visible
def championship_qualifying_standings(request, championship_id):
    """Minigioco qualifiche: somma dei punti ottenuti nelle qualifiche del sabato."""
    championship, current_championship_player, context = _section_context(
        request, championship_id, "standings_qualifying"
    )

    stats = _qualifying_points_by_player(championship)
    players = ChampionshipPlayer.objects.filter(
        championship=championship
    ).select_related("league")

    # Ordine dal servizio: punti qualifica e spareggi della generale (#169)
    rows = []
    for player, _ in standings.rank_qualifying_players(players):
        entry = stats.get(player.id) or {"points": 0, "played": 0, "best": 0}
        played = entry["played"]
        rows.append(
            {
                "player": player,
                "values": {
                    "points": _number(entry["points"]),
                    "average": _number(entry["points"] / played if played else None),
                    "best": _number(entry["best"]) if played else "—",
                    "played": _number(played),
                },
            }
        )

    return _render_standings(
        request,
        context,
        title="Classifica qualifiche",
        subtitle="Punti raccolti nelle qualifiche del sabato",
        groups=(
            {
                "label": "Punti qualifica",
                "columns": (
                    {
                        "label": "Totale",
                        "key": "points",
                        "kind": "num",
                        "emphasis": True,
                    },
                    {"label": "Media", "key": "average", "kind": "soft"},
                    {"label": "Migliore", "key": "best", "kind": "soft"},
                ),
            },
            {
                "label": "Qualifiche",
                "columns": ({"label": "Valutate", "key": "played", "kind": "num"},),
            },
        ),
        rows=rows,
        show_league_column=True,
        legend=(
            {
                "term": "Weekend classico",
                "description": "Punti in base alla posizione in griglia del pilota scelto: 10 al P16, 100 al P10, 1000 alla pole.",
            },
            {
                "term": "Weekend sprint",
                "description": (
                    f"Punti in base al livello raggiunto dal pronostico: "
                    f"{rules.QUALIFYING_MULTICHOICE_BONUS_RULES['q1_pass']['qualifying_points']} col Q1, "
                    f"{rules.QUALIFYING_MULTICHOICE_BONUS_RULES['q2_pass']['qualifying_points']} col Q2, "
                    f"{rules.QUALIFYING_MULTICHOICE_BONUS_RULES['q3_top3']['qualifying_points']} con l'en plein sulla top 3."
                ),
            },
            {
                "term": "Valutate",
                "description": "Qualifiche giocate di cui è già arrivata la griglia di partenza del Gran Premio: le altre non contano ancora.",
            },
            {
                "term": "A parità di punti",
                "description": (
                    "Come nella classifica generale: passa avanti chi ha meno sucate, poi chi ha "
                    "più magate, poi chi ha più fantamilioni rimasti e infine chi si è iscritto prima."
                ),
            },
            {
                "term": "Da sapere",
                "description": (
                    "Questi punti non entrano nel totale della classifica generale: sono un minigioco a sé, "
                    "e lì sono il primo spareggio."
                ),
            },
        ),
    )


# ── Classifica campionato sprint ───────────────────────────────────────────────
@login_required
@championship_visible
def championship_sprint_standings(request, championship_id):
    """Minigioco sprint: punti delle sole gare sprint, shootout incluso."""
    championship, current_championship_player, context = _section_context(
        request, championship_id, "standings_sprint"
    )

    players = ChampionshipPlayer.objects.filter(
        championship=championship
    ).select_related("league")

    # Ordine e statistiche dal servizio: punti e spareggi D.3 (#169)
    rows = [
        {
            "player": player,
            # Badge accanto al nome (#342)
            "last_outbrake_used": costs.has_used_last_outbrake(player=player),
            "values": {
                "points": _number(stats["points"]),
                "fia_points": _number(stats["fia_points"]),
                "bonus": _number(stats["bonus"]),
                "races": _number(stats["races"]),
                "sprint_qualifying_choices": _number(stats["sprint_qualifying_choices"]),
                "spent": _number(stats["spent"]),
                "credit_left": _number(player.available_credit),
            },
        }
        for player, stats in standings.rank_sprint_players(players)
    ]

    return _render_standings(
        request,
        context,
        title="Classifica campionato sprint",
        subtitle="Solo le sprint: Qualifiche Sprint del venerdì e gara Sprint",
        groups=(
            {
                "label": "Punti sprint",
                "columns": (
                    {
                        "label": "Totale",
                        "key": "points",
                        "kind": "num",
                        "emphasis": True,
                    },
                    {"label": "Punti FIA", "key": "fia_points", "kind": "soft"},
                    {
                        "label": "Bonus Qualifiche Sprint",
                        "key": "bonus",
                        "kind": "soft",
                        "tone": "ok",
                    },
                ),
            },
            # Gli spareggi D.3 restano in vista per capire l'ordine (#169)
            {
                "label": "Scelte",
                "columns": (
                    {"label": "Sprint", "key": "races", "kind": "num"},
                    {
                        "label": "Qualifiche Sprint",
                        "key": "sprint_qualifying_choices",
                        "kind": "num",
                    },
                ),
            },
            {
                "label": "Fantamilioni",
                "columns": (
                    {"label": "Spesi", "key": "spent", "kind": "num"},
                    {"label": "Rimasti", "key": "credit_left", "kind": "num"},
                ),
            },
        ),
        rows=rows,
        show_league_column=True,
        legend=(
            {
                "term": "Punti FIA",
                "description": "Punti ufficiali presi nella Sprint dai piloti schierati.",
            },
            {
                "term": "Bonus Qualifiche Sprint",
                "description": (
                    "Punti aggiunti dal pronostico sulle Qualifiche Sprint, a cascata: "
                    f"+{rules.SPRINT_BONUS_RULES['sq2_hit']['points_modifier']} con SQ1 e SQ2 "
                    f"indovinati, +{rules.SPRINT_BONUS_RULES['sq3_hit']['points_modifier']} "
                    "con tutti e tre i turni."
                ),
            },
            {
                "term": "Scelte",
                "description": (
                    "Sprint e Qualifiche Sprint in cui il giocatore ha fatto la sua scelta. "
                    "Contano solo quelle già iniziate."
                ),
            },
            {
                "term": "A parità di punti",
                "description": (
                    "Passa avanti chi ha più scelte nelle Sprint, poi nelle Qualifiche Sprint, "
                    "poi chi ha più bonus delle Qualifiche Sprint, chi ha speso meno fantamilioni "
                    "nelle Sprint, chi ne ha più rimasti e infine chi si è iscritto prima."
                ),
            },
            {
                "term": "Da sapere",
                "description": "Il totale è già compreso nella classifica generale: qui è isolato il solo contributo delle sprint.",
            },
        ),
    )


@login_required
@championship_visible
def championship_info(request, championship_id):
    """Sezione info: leghe del campionato e manager che lo gestiscono. Il
    regolamento sta nella pagina pubblica del gioco (#81, #230)."""
    championship, _, context = _section_context(request, championship_id, "info")

    user_managers = ChampionshipManager.objects.filter(
        championship=championship
    ).select_related("user")

    is_manager = any(m.user_id == request.user.id for m in user_managers)

    context.update(
        {
            # annotate: evita una query per lega sul conteggio dei partecipanti
            "leagues": championship.leagues.annotate(
                participants_count=Count("participants")
            ),
            "managers": ChampionshipPlayer.objects.filter(
                championship=championship,
                user__in=[m.user for m in user_managers],
            ).select_related("league"),
            "is_manager": is_manager,
            # Il link d'invito si genera al volo dal token firmato: nessuna riga da
            # salvare, ma nemmeno un elenco di chi è stato invitato.
            "invite_url": build_invite_url(request, championship)
            if is_manager
            else None,
        }
    )

    return render(request, "fantaApp/championship_info.html", context)


@login_required
@championship_visible
def championship_calendar(request, championship_id):
    """Sezione calendario: tutti i weekend della stagione del campionato."""
    championship, _, context = _section_context(request, championship_id, "calendar")

    # select_related: il template legge w.circuit.name per ogni weekend
    # ponytail: cancelled weekends are hidden (#161); showing them as not
    # clickable and marked "Cancellato" is a possible future improvement
    context["weekends"] = (
        Weekend.objects.filter(season=championship.year, deleted_at__isnull=True)
        .select_related("circuit")
        .order_by("round_number")
    )

    return render(request, "fantaApp/championship_calendar.html", context)


# ───────────────────────────────────────────────────────────────────────────────
#  Sessioni di un weekend
# ───────────────────────────────────────────────────────────────────────────────
# Ordine di svolgimento in pista, con la pagina di scelta e quella dei risultati
# (None: le Qualifiche Sprint non hanno ancora la loro pagina, #197).
# Rispecchia l'elenco costruito in views.weekend.weekend_detail.
_SESSION_SPECS = (
    (
        "qualifyings",
        "sprint",
        "Qualifiche Sprint",
        "sprint_race_qualifying_choice",
        "sprint_race_qualifying_results",
    ),
    ("races", "sprint", "Sprint", "sprint_race_choice", "sprint_race_results"),
    (
        "qualifyings",
        "regular",
        "Qualifiche",
        "race_qualifying_choice",
        "race_qualifying_results",
    ),
    ("races", "regular", "Gran Premio", "regular_race_choice", "regular_race_results"),
)


def _weekend_sessions(weekend):
    """
    Sessioni presenti nel weekend, nell'ordine in cui si corrono.
    Legge dai prefetch di races/qualifyings: nessuna query per weekend.
    """
    sessions = []
    for related_name, subtype, label, url_name, results_url_name in _SESSION_SPECS:
        event = next(
            (e for e in getattr(weekend, related_name).all() if e.type == subtype),
            None,
        )
        if event is None:
            continue
        # Il prefetch non popola il FK inverso: lo si imposta a mano, così
        # helper.event_start() non emette una query per ogni sessione.
        event.weekend = weekend
        sessions.append(
            {
                "label": label,
                "entity": "qualifying" if related_name == "qualifyings" else "race",
                "subtype": subtype,
                "event": event,
                "url_name": url_name,
                "results_url_name": results_url_name,
                "start": helper.event_start(event),
                "has_started": helper._event_has_started(event),
            }
        )
    return sessions


def _mark_missing_grids(sessions):
    """Pulsanti secondo lo stato (#193, #61): una gara senza griglia non si può
    ancora scegliere. Aggiunge grid_missing a ogni sessione; una query per tutte
    le gare."""
    race_ids = [s["event"].id for s in sessions if s["entity"] == "race"]
    with_grid = set(
        RaceStartingGrid.objects.filter(race_id__in=race_ids).values_list(
            "race_id", flat=True
        )
    )
    for session in sessions:
        session["grid_missing"] = (
            session["entity"] == "race"
            and not session["has_started"]
            and session["event"].id not in with_grid
        )


def _season_weekends(season):
    """Weekend della stagione non cancellati (#161), pronti per _weekend_sessions()."""
    return (
        Weekend.objects.filter(season=season, deleted_at__isnull=True)
        .select_related("circuit")
        .prefetch_related("races", "qualifyings")
        .order_by("round_number")
    )


def _player_choice_index(player, season):
    """Coppie (entity, event_id) per cui il giocatore ha già registrato una scelta."""
    made = {
        ("race", race_id)
        for race_id in PlayerRaceChoice.objects.filter(
            player=player, race__weekend__season=season
        ).values_list("race_id", flat=True)
    }
    for queryset in (
        PlayerQualifyingChoice.objects.filter(
            player=player, qualifying__weekend__season=season
        ),
        PlayerQualifyingMultiChoice.objects.filter(
            player=player, qualifying__weekend__season=season
        ),
        PlayerSprintQualifyingChoice.objects.filter(
            player=player, qualifying__weekend__season=season
        ),
    ):
        made.update(
            ("qualifying", qualifying_id)
            for qualifying_id in queryset.values_list("qualifying_id", flat=True)
        )
    return made


def _open_weekends(championship, player):
    """
    Weekend della stagione con sessioni ancora aperte, in ordine, e il numero
    totale di scelte che il giocatore deve ancora fare (None = non iscritto:
    nessuna scelta risulta fatta). Le gare che il giocatore non può più
    scegliere (#342) non contano tra le scelte da fare.
    """
    already_chosen = set()
    if player:
        already_chosen = _player_choice_index(player, championship.year)

    open_weekends = []
    pending_count = 0
    lock_cache = {}
    for weekend in _season_weekends(championship.year):
        all_sessions = _weekend_sessions(weekend)
        # Una sessione senza orario non risulta mai iniziata: a GP partito conta
        # come chiusa, o un dato mancante terrebbe aperto il weekend per sempre
        # (#243, il dato sbagliato è #242). Senza orario del GP resta aperta.
        gp_started = any(
            session["has_started"]
            for session in all_sessions
            if session["entity"] == "race" and session["subtype"] == "regular"
        )
        sessions = []
        for session in all_sessions:
            session["has_choice"] = (
                session["entity"],
                session["event"].id,
            ) in already_chosen
            if session["has_started"] or (gp_started and session["start"] is None):
                continue  # sessione chiusa: la scelta non è più modificabile
            sessions.append(session)
        _mark_race_locks(player, all_sessions, lock_cache)
        pending = sum(
            1
            for session in sessions
            if not session["has_choice"] and not session["locked_reason"]
        )
        pending_count += pending
        if sessions:
            open_weekends.append(
                {
                    "weekend": weekend,
                    "sessions": sessions,
                    # Anche le sessioni già iniziate: Prossimo weekend mostra per
                    # quelle il pulsante dei risultati (#193).
                    "all_sessions": all_sessions,
                    "pending": pending,
                    # Prima sessione che chiude: è la scadenza vera del weekend.
                    "deadline": sessions[0]["start"],
                }
            )
    return open_weekends, pending_count


@login_required
@championship_visible
def championship_next_weekend(request, championship_id):
    """
    Gioca → Prossimo weekend: il prossimo weekend da giocare, in evidenza, e in
    coda gli altri weekend con scelte ancora aperte. I weekend aperti li calcola
    già _section_context.
    """
    championship, current_championship_player, context = _section_context(
        request, championship_id, "next_weekend"
    )
    context.update(_credits_context(current_championship_player))

    open_weekends = context["open_weekends"]
    next_weekend = open_weekends[0] if open_weekends else None
    if next_weekend:
        sessions = next_weekend["all_sessions"]
        _mark_missing_grids(sessions)
        context["choice_counts"] = _choice_counts(
            championship, current_championship_player, sessions
        )
        # Conteggio cliccabile e «Scelte di tutti» dal via, come nella pagina
        # del weekend (#285): all_choices_url su ogni sessione.
        weekend_page_links(
            request,
            championship,
            next_weekend["weekend"],
            current_championship_player,
            sessions,
            "?from=play",
        )
    context.update(
        {
            "next_weekend": next_weekend,
            "other_weekends": open_weekends[1:],
            "choice_notices": pc.pending_choice_notices(current_championship_player),
        }
    )
    return render(request, "fantaApp/championship_next_weekend.html", context)


def _choice_counts(championship, player, sessions):
    """Quanti giocatori hanno già una scelta salvata per ogni sessione (#201):
    nella lega di chi guarda e in tutto il campionato. Solo numeri, mai chi né
    cosa. «Ha scelto» è la stessa regola del badge «Scelta effettuata».
    Aggiunge chosen_league e chosen_total a ogni sessione; query costanti."""
    players = list(
        ChampionshipPlayer.objects.filter(championship=championship).values_list(
            "id", "league_id"
        )
    )
    league_id = player.league_id if player else None
    league_players = {pid for pid, lid in players if league_id and lid == league_id}

    chosen = _players_with_choice(championship, sessions)
    for session in sessions:
        made = chosen[(session["entity"], session["event"].id)]
        session["chosen_total"] = len(made)
        session["chosen_league"] = len(made & league_players)
    return {"league_size": len(league_players), "total": len(players)}


# Nomi degli slot come nelle pagine di scelta: le etichette del modello sono in
# inglese («Pass Q1», «Out in SQ1») e il backend resta in inglese (#101). Per le
# Qualifiche Sprint, le posizioni che fanno indovinare il turno (#381).
_CHOICE_SLOT_LABELS = {
    "q1_pass": "Passano il Q1",
    "q2_pass": "Passano il Q2",
    "q3_top3": "Top 3 in Q3",
    **SHOOTOUT_POSITIONS,
}


def _players_with_choice(championship, sessions):
    """Per ogni sessione, chiave (entity, event_id), gli id dei giocatori del
    campionato con una scelta salvata (#201, #71). Una query per tipo di scelta,
    qualunque sia il numero di giocatori."""
    chosen = defaultdict(set)
    race_ids = [s["event"].id for s in sessions if s["entity"] == "race"]
    for race_id, player_id in PlayerRaceChoice.objects.filter(
        race_id__in=race_ids, player__championship=championship
    ).values_list("race_id", "player_id"):
        chosen[("race", race_id)].add(player_id)
    qualifying_ids = [s["event"].id for s in sessions if s["entity"] == "qualifying"]
    for model in (
        PlayerQualifyingChoice,
        PlayerQualifyingMultiChoice,
        PlayerSprintQualifyingChoice,
    ):
        for qualifying_id, player_id in model.objects.filter(
            qualifying_id__in=qualifying_ids, player__championship=championship
        ).values_list("qualifying_id", "player_id"):
            chosen[("qualifying", qualifying_id)].add(player_id)
    return chosen


@login_required
@championship_visible
def championship_my_choices(request, championship_id):
    """Sezione riepilogo: scelte effettuate e punti ottenuti, weekend per weekend."""
    championship, current_championship_player, context = _section_context(
        request, championship_id, "my_choices"
    )
    context.update(_credits_context(current_championship_player))

    if current_championship_player is None:
        context["weekend_summaries"] = []
        return render(request, "fantaApp/championship_my_choices.html", context)

    season = championship.year
    player = current_championship_player

    # Scelte e risultati della stagione, caricati in blocco e raggruppati per evento.
    race_choices = defaultdict(list)
    for choice in (
        PlayerRaceChoice.objects.filter(player=player, race__weekend__season=season)
        .select_related("driver", "driver__team")
        .order_by("-is_pupillo", "driver__last_name")
    ):
        race_choices[choice.race_id].append(choice)

    race_results = {
        result.race_id: result
        for result in PlayerRaceResult.objects.filter(
            player=player, race__weekend__season=season
        )
    }

    # Le scelte di qualifica si raggruppano per slot: un multi-choice può avere
    # sei piloti sullo stesso slot, ripetere l'etichetta per ognuno è illeggibile.
    slots_by_qualifying = defaultdict(dict)
    for choice in PlayerQualifyingChoice.objects.filter(
        player=player, qualifying__weekend__season=season
    ).select_related("driver", "driver__team"):
        slots_by_qualifying[choice.qualifying_id].setdefault(
            "Pilota scelto", []
        ).append(choice)
    for model in (PlayerQualifyingMultiChoice, PlayerSprintQualifyingChoice):
        for choice in (
            model.objects.filter(player=player, qualifying__weekend__season=season)
            .select_related("driver", "driver__team")
            .order_by("selection_slot", "driver__last_name")
        ):
            (
                slots_by_qualifying[choice.qualifying_id]
                .setdefault(_CHOICE_SLOT_LABELS[choice.selection_slot], [])
                .append(choice)
            )

    qualifying_slots = {
        qualifying_id: [
            {"slot": label, "choices": choices} for label, choices in labels.items()
        ]
        for qualifying_id, labels in slots_by_qualifying.items()
    }

    # Scuderia di ogni pilota weekend per weekend (#82), in una query sola.
    teams = weekend_teams(weekend__season=season)

    weekend_summaries = []
    skipped_weekends = []
    season_points = 0.0
    season_spent = 0
    for weekend in _season_weekends(season):
        sessions = []
        weekend_points = 0.0
        weekend_spent = 0
        has_activity = False
        has_started = False
        is_scored = False

        for session in _weekend_sessions(weekend):
            has_started = has_started or session["has_started"]
            event_id = session["event"].id

            if session["entity"] == "race":
                choices = race_choices.get(event_id, [])
                result = race_results.get(event_id)
                session["choices"] = choices
                session["result"] = result
                # A missed choice has no choices: its spend is the penalty (#154)
                session["spent"] = (
                    sum(choice.spent_amount for choice in choices)
                    if choices
                    else (result.credit_spent if result else 0)
                )
                weekend_spent += session["spent"]
                if result:
                    weekend_points += result.total_points
                    is_scored = True
                has_activity = has_activity or bool(choices) or result is not None
                use_weekend_teams(
                    weekend, (choice.driver for choice in choices), teams=teams
                )
            else:
                session["slots"] = qualifying_slots.get(event_id, [])
                has_activity = has_activity or bool(session["slots"])
                use_weekend_teams(
                    weekend,
                    (
                        choice.driver
                        for slot in session["slots"]
                        for choice in slot["choices"]
                    ),
                    teams=teams,
                )

            sessions.append(session)

        if not has_activity:
            # Weekend già iniziato ma mai giocato: si riassume in una riga sola,
            # per non riempire la pagina di card vuote. Quelli futuri sono in "Da giocare".
            if has_started:
                skipped_weekends.append(weekend)
            continue

        season_points += weekend_points
        season_spent += weekend_spent
        weekend_summaries.append(
            {
                "weekend": weekend,
                "sessions": sessions,
                "points": weekend_points,
                "spent": weekend_spent,
                # Senza PlayerRaceResult il punteggio non è "zero": non è ancora stato
                # calcolato, e il template deve dirlo invece di mostrare uno 0 grande.
                "is_scored": is_scored,
                # Riepilogo del weekend di tutti i giocatori (#215), dal via.
                "has_started": has_started,
            }
        )

    weekend_summaries.reverse()  # il weekend più recente per primo

    context.update(
        {
            "weekend_summaries": weekend_summaries,
            "skipped_weekends": skipped_weekends,
            "season_points": season_points,
            "season_spent": season_spent,
            "played_count": len(weekend_summaries),
        }
    )
    return render(request, "fantaApp/championship_my_choices.html", context)

from django.urls import path
from django.views.generic import RedirectView

from fantaApp.views import (
    auth,
    dashboard,
    invites,
    qualifying_results,
    sprint_qualifying_results,
    weekend,
)
from fantaApp.views.site import race_results as site_race_results
from fantaApp.views.account import overview as account_overview
from fantaApp.views.account import profile as account_profile
from fantaApp.views.account import security as account_security
from fantaApp.views.championship import entry as championship_entry
from fantaApp.views.all_choices import race_qualifying as all_choices_race_qualifying
from fantaApp.views.all_choices import regular_race as all_choices_regular_race
from fantaApp.views.all_choices import sprint_race as all_choices_sprint_race
from fantaApp.views.all_choices import weekend_summary as all_choices_weekend
from fantaApp.views.championship import leave as championship_leave
from fantaApp.views.championship import manage as championship_manage
from fantaApp.views.championships import search as championship_search
from fantaApp.views.game import landing as game_landing
from fantaApp.views.game import faq as game_faq
from fantaApp.views.game import rules as game_rules
from fantaApp.views.site import about, favicon, home, privacy, standings_drivers, terms

urlpatterns = [
    path("", home.home, name="home"),
    path("favicon.ico", favicon.favicon, name="favicon"),
    path(
        "results/<int:season>/<int:round_number>/",
        site_race_results.race_results,
        name="f1_race_results",
    ),
    path(
        "standings/drivers/",
        standings_drivers.standings_drivers,
        name="f1_drivers_standings",
    ),
    path("game/", game_landing.landing, name="game"),
    path("game/rules/", game_rules.rules, name="game_rules"),
    path("game/faq/", game_faq.faq, name="game_faq"),
    path("about/", about.about, name="about"),
    path("privacy/", privacy.privacy, name="privacy"),
    path("terms/", terms.terms, name="terms"),
    path("auth/register/", auth.register, name="register"),
    path("auth/login/", auth.login, name="login"),
    path("auth/logout/", auth.logout, name="logout"),
    path("auth/google/", auth.google_login, name="google_login"),
    path("auth/google/callback/", auth.google_callback, name="google_callback"),
    path("auth/google/signup/", auth.google_signup, name="google_signup"),
    path("account/", account_overview.overview, name="account"),
    path("account/profile/", account_profile.profile, name="account_profile"),
    path("account/security/", account_security.security, name="account_security"),
    path("championships/", dashboard.user_dashboard, name="user_dashboard"),
    path("championships/search/", championship_search.search, name="championship_search"),
    path(
        "championships/create/",
        dashboard.create_championship,
        name="create_championship",
    ),
    path(
        "championships/<int:championship_id>/join/",
        invites.join_championship,
        name="join_championship",
    ),
    # Invito: il token va in fondo al percorso perché è quello che si incolla in chat.
    path("championships/invite/", invites.invite_redeem, name="invite_redeem"),
    path(
        "championships/invite/<str:token>/", invites.invite_accept, name="invite_accept"
    ),
    # Ingresso del campionato: Gioca, Gestione o Generale (#155). Il nome 'championship_dashboard'
    # resta per i link che "aprono il campionato": card dei miei campionati,
    # banner, rimandi dopo l'iscrizione.
    path(
        "championships/<int:championship_id>/",
        championship_entry.entry,
        name="championship_dashboard",
    ),
    # Sezione Gioca: il prossimo weekend da giocare.
    path(
        "championships/<int:championship_id>/play/",
        dashboard.championship_next_weekend,
        name="championship_next_weekend",
    ),
    path(
        "championships/<int:championship_id>/my-choices/",
        dashboard.championship_my_choices,
        name="championship_my_choices",
    ),
    path(
        "championships/<int:championship_id>/calendar/",
        dashboard.championship_calendar,
        name="championship_calendar",
    ),
    # Sezione Classifiche: lega, generale e i due minigiochi.
    path(
        "championships/<int:championship_id>/standings/league/",
        dashboard.championship_league_standings,
        name="championship_league_standings",
    ),
    path(
        "championships/<int:championship_id>/standings/general/",
        dashboard.championship_general_standings,
        name="championship_general_standings",
    ),
    path(
        "championships/<int:championship_id>/standings/qualifying/",
        dashboard.championship_qualifying_standings,
        name="championship_qualifying_standings",
    ),
    path(
        "championships/<int:championship_id>/standings/sprint/",
        dashboard.championship_sprint_standings,
        name="championship_sprint_standings",
    ),
    path(
        "championships/<int:championship_id>/info/",
        dashboard.championship_info,
        name="championship_info",
    ),
    # Sezione Gestione: solo per i manager del campionato.
    path(
        "championships/<int:championship_id>/manage/players/",
        championship_manage.players,
        name="championship_manage_players",
    ),
    path(
        "championships/<int:championship_id>/manage/players/<int:player_id>/promote/",
        championship_manage.promote_manager,
        name="championship_promote_manager",
    ),
    path(
        "championships/<int:championship_id>/manage/players/<int:player_id>/demote/",
        championship_manage.demote_manager,
        name="championship_demote_manager",
    ),
    path(
        "championships/<int:championship_id>/manage/requests/<int:request_id>/accept/",
        championship_manage.accept_join_request,
        name="championship_accept_join_request",
    ),
    path(
        "championships/<int:championship_id>/manage/requests/<int:request_id>/reject/",
        championship_manage.reject_join_request,
        name="championship_reject_join_request",
    ),
    # Disiscrizione: pagina (GET) e azione (POST) sullo stesso indirizzo (#160).
    path(
        "championships/<int:championship_id>/leave/",
        championship_leave.leave,
        name="championship_leave",
    ),
    path(
        "championships/<int:championship_id>/weekends/<int:weekend_id>/",
        weekend.weekend_detail,
        name="weekend_details",
    ),
    # 1. Qualifying sprint (3 piloti)
    path(
        "championships/<int:championship_id>/weekends/<int:weekend_id>/qualifying/sprint/<int:event_id>/choice/",
        weekend.sprint_qualifying_choice,
        name="sprint_race_qualifying_choice",
    ),
    # 2.a. Qualifying weekend regular (1 pilota)
    path(
        "championships/<int:championship_id>/weekends/<int:weekend_id>/"
        "qualifying/race/<int:event_id>/choice/",
        weekend.race_qualifying_choice,
        name="race_qualifying_choice",
    ),
    # 2.b. Qualifying weekend sprint (slot driver / old format)
    path(
        "championships/<int:championship_id>/weekends/<int:weekend_id>/"
        "qualifying/old_format/<int:event_id>/choice/",
        weekend.race_qualifying_choice,
        name="race_qualifying_multi_choice",
    ),
    # 4. Sprint-Race (2 piloti, no pupillo)
    path(
        "championships/<int:championship_id>/weekends/<int:weekend_id>/"
        "race/sprint/<int:event_id>/choice/",
        weekend.sprint_race_choice,
        name="sprint_race_choice",
    ),
    # 5. Grand Prix domenica (2 piloti + pupillo)
    path(
        "championships/<int:championship_id>/weekends/<int:weekend_id>/"
        "race/regular/<int:event_id>/choice/",
        weekend.regular_race_choice,
        name="regular_race_choice",
    ),
    # 6a. Weekend sprint results
    path(
        "championships/<int:championship_id>/weekends/<int:weekend_id>/"
        "race/sprint/<int:event_id>/results/",
        weekend.sprint_race_results,
        name="sprint_race_results",
    ),
    # 6b. Weekend regular results
    path(
        "championships/<int:championship_id>/weekends/<int:weekend_id>/"
        "race/regular/<int:event_id>/results/",
        weekend.regular_race_results,
        name="regular_race_results",
    ),
    # 6c. Risultati della qualifica del sabato, weekend regular (#195)
    path(
        "championships/<int:championship_id>/weekends/<int:weekend_id>/"
        "qualifying/race/<int:event_id>/results/",
        qualifying_results.race_qualifying_results,
        name="race_qualifying_results",
    ),
    # 6d. Risultati delle Qualifiche Sprint del venerdì (#197)
    path(
        "championships/<int:championship_id>/weekends/<int:weekend_id>/"
        "qualifying/sprint/<int:event_id>/results/",
        sprint_qualifying_results.sprint_qualifying_results,
        name="sprint_race_qualifying_results",
    ),
    # Scelte dei giocatori nel Gran Premio, dal via (#203)
    path(
        "championships/<int:championship_id>/weekends/<int:weekend_id>/"
        "race/regular/<int:event_id>/all-choices/",
        all_choices_regular_race.regular_race_all_choices,
        name="regular_race_all_choices",
    ),
    # Scelte dei giocatori nella Sprint, dal via (#204)
    path(
        "championships/<int:championship_id>/weekends/<int:weekend_id>/"
        "race/sprint/<int:event_id>/all-choices/",
        all_choices_sprint_race.sprint_race_all_choices,
        name="sprint_race_all_choices",
    ),
    # Scelte dei giocatori nelle Qualifiche del sabato, dal via (#205)
    path(
        "championships/<int:championship_id>/weekends/<int:weekend_id>/"
        "qualifying/race/<int:event_id>/all-choices/",
        all_choices_race_qualifying.race_qualifying_all_choices,
        name="race_qualifying_all_choices",
    ),
    # Riepilogo del weekend per giocatore, dal via della prima sessione (#208)
    path(
        "championships/<int:championship_id>/weekends/<int:weekend_id>/all-choices/",
        all_choices_weekend.weekend_all_choices,
        name="weekend_all_choices",
    ),
    # Indirizzi vecchi (prima di #89) che possono stare nei segnalibri o nelle chat:
    # portano alla pagina nuova invece di dare 404.
    path(
        "dashboard/account/",
        RedirectView.as_view(pattern_name="user_dashboard", permanent=True),
        name="legacy_user_dashboard",
    ),
    path(
        "dashboard/championships/<int:championship_id>/",
        RedirectView.as_view(pattern_name="championship_dashboard", permanent=True),
        name="legacy_championship_dashboard",
    ),
    path(
        "campionati/invito/<str:token>/",
        RedirectView.as_view(pattern_name="invite_accept", permanent=True),
        name="legacy_invite_accept",
    ),
]

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import Client
from django.utils import timezone

from fantaApp.models import (
    Championship,
    ChampionshipManager,
    ChampionshipPlayer,
    Circuit,
    Driver,
    League,
    Qualifying,
    QualifyingResult,
    Race,
    RaceResult,
    RaceStartingGrid,
    Team,
    Weekend,
    WeekendParticipant,
)


class WeekendPagesFixture:
    """Stagione minima per aprire ogni pagina: un weekend regular e uno sprint,
    con sessioni, roster, griglia e risultati, più un campionato con un giocatore."""

    # Pagine aperte anche senza login.
    PUBLIC_PAGES = {
        "home",
        "game",
        "game_rules",
        "game_faq",
        "f1_drivers_standings",
        "login",
        "register",
        "about",
        "privacy",
        "terms",
    }
    # Pagine pubbliche con argomenti (#134): rotta -> args nel fixture.
    PUBLIC_PAGES_WITH_ARGS = {"f1_race_results": [2026, 1]}

    def setUp(self):
        self.client = Client()
        self.user = get_user_model().objects.create_user(
            username="giocatore", email="giocatore@example.com", password="password123"
        )
        # Ha un account ma non gioca nel campionato (#58).
        self.outsider = get_user_model().objects.create_user(
            username="spettatore", email="spettatore@example.com", password="password123"
        )

        self.championship = Championship.objects.create(name="Smoke Cup", year=2026)
        self.league = League.objects.create(championship=self.championship, name="Lega")
        # Senza il giocatore: la pagina di iscrizione si apre invece di rimandare al campionato.
        # Next season: the 2026 weekends below would have closed enrollment (#148).
        self.open_championship = Championship.objects.create(
            name="Open Cup", year=2027, is_private=False
        )
        League.objects.create(championship=self.open_championship, name="Lega Aperta")
        ChampionshipManager.objects.create(
            user=self.user, championship=self.championship
        )
        ChampionshipPlayer.objects.create(
            user=self.user,
            championship=self.championship,
            league=self.league,
            player_name="Giocatore",
        )

        circuit = Circuit.objects.create(
            name="Monza", country="Italy", location="Monza", api_id="circuit-monza"
        )
        team = Team.objects.create(
            name="Scuderia Smoke",
            short_name="SMK",
            api_id="team-smoke",
            nationality="IT",
        )
        drivers = [
            Driver.objects.create(
                first_name=f"Pilota{n}",
                last_name=f"Smoke{n}",
                number=n,
                short_name=f"SM{n}",
                team=team,
                season=2026,
                api_id=f"drv-smoke-{n}",
            )
            for n in (1, 2)
        ]

        future = timezone.now() + timedelta(days=7)
        self.regular_weekend = Weekend.objects.create(
            circuit=circuit,
            event_name="GP Regular",
            round_number=1,
            season=2026,
            weekend_type="regular",
            qualifying_start=future,
            race_start=future + timedelta(days=1),
        )
        self.sprint_weekend = Weekend.objects.create(
            circuit=circuit,
            event_name="GP Sprint",
            round_number=2,
            season=2026,
            weekend_type="sprint",
            sprint_qualifying_start=future + timedelta(days=7),
            sprint_start=future + timedelta(days=8),
            qualifying_start=future + timedelta(days=8),
            race_start=future + timedelta(days=9),
        )
        self.regular_qualifying = Qualifying.objects.create(
            weekend=self.regular_weekend, type="regular"
        )
        self.regular_race = Race.objects.create(
            weekend=self.regular_weekend, type="regular"
        )
        self.sprint_qualifying = Qualifying.objects.create(
            weekend=self.sprint_weekend, type="sprint"
        )
        self.sprint_race = Race.objects.create(
            weekend=self.sprint_weekend, type="sprint"
        )
        self.sprint_weekend_qualifying = Qualifying.objects.create(
            weekend=self.sprint_weekend, type="regular"
        )
        Race.objects.create(weekend=self.sprint_weekend, type="regular")

        for weekend in (self.regular_weekend, self.sprint_weekend):
            for driver in drivers:
                WeekendParticipant.objects.create(
                    weekend=weekend, driver=driver, team=team
                )
        # Classifica della qualifica del sabato: la pagina dei risultati (#195)
        # si apre senza aspettare il via.
        for position, driver in enumerate(drivers, start=1):
            QualifyingResult.objects.create(
                qualifying=self.regular_qualifying,
                driver=driver,
                position=position,
                q1_position=position,
                q1_time=timedelta(minutes=1, seconds=20 + position, milliseconds=123),
            )
        # Classifica delle Qualifiche Sprint (#197), per lo stesso motivo.
        for position, driver in enumerate(drivers, start=1):
            QualifyingResult.objects.create(
                qualifying=self.sprint_qualifying,
                driver=driver,
                position=position,
                q1_position=position,
                q1_time=timedelta(minutes=1, seconds=30 + position, milliseconds=456),
            )
        for race in (self.regular_race, self.sprint_race):
            for position, driver in enumerate(drivers, start=1):
                RaceStartingGrid.objects.create(
                    race=race, driver=driver, position=position
                )
                RaceResult.objects.create(
                    race=race,
                    driver=driver,
                    position=position,
                    status="Finished",
                    starting_grid=position,
                )

    def pages(self):
        """Rotta -> args delle pagine che si aprono con una GET e rispondono 200."""
        c = self.championship.id
        rw, sw = self.regular_weekend.id, self.sprint_weekend.id
        return {
            "account": [],
            "account_profile": [],
            "account_security": [],
            "user_dashboard": [],
            "create_championship": [],
            "join_championship": [self.open_championship.id],
            "championship_search": [],
            "championship_dashboard": [c],
            "championship_next_weekend": [c],
            "championship_my_choices": [c],
            "championship_calendar": [c],
            "championship_league_standings": [c],
            "championship_general_standings": [c],
            "championship_qualifying_standings": [c],
            "championship_sprint_standings": [c],
            "championship_info": [c],
            "championship_manage_players": [c],
            "championship_leave": [c],
            "weekend_details": [c, rw],
            "sprint_race_qualifying_choice": [c, sw, self.sprint_qualifying.id],
            "race_qualifying_choice": [c, rw, self.regular_qualifying.id],
            "race_qualifying_multi_choice": [c, sw, self.sprint_weekend_qualifying.id],
            "sprint_race_choice": [c, sw, self.sprint_race.id],
            "regular_race_choice": [c, rw, self.regular_race.id],
            "sprint_race_results": [c, sw, self.sprint_race.id],
            "regular_race_results": [c, rw, self.regular_race.id],
            "race_qualifying_results": [c, rw, self.regular_qualifying.id],
            "sprint_race_qualifying_results": [c, sw, self.sprint_qualifying.id],
            "regular_race_all_choices": [c, rw, self.regular_race.id],
            "sprint_race_all_choices": [c, sw, self.sprint_race.id],
            "race_qualifying_all_choices": [c, rw, self.regular_qualifying.id],
            "weekend_all_choices": [c, rw],
        }


class PublicChampionshipMixin:
    """Il campionato del fixture nasce privato, e un privato lo vedono solo i
    suoi giocatori e manager (#50): le classi che provano chi non è iscritto
    lo rendono pubblico, l'unico caso in cui quelle pagine si aprono ancora."""

    def setUp(self):
        super().setUp()
        self.championship.is_private = False
        self.championship.save(update_fields=["is_private"])

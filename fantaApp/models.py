from django.core.exceptions import ValidationError
from django.db import models
from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.core.exceptions import ObjectDoesNotExist
import uuid


class CustomUserManager(BaseUserManager):
    def create_user(self, username, email, password=None, **extra_fields):
        if not username:
            raise ValueError("The Username must be set")

        if not email:
            raise ValueError("The Email must be set")

        email = self.normalize_email(email)
        user_type = extra_fields.get("user_type", "user")
        extra_fields.setdefault("user_type", user_type)

        if user_type == "admin":
            extra_fields["is_staff"] = True
            extra_fields["is_superuser"] = True
        elif user_type == "staff":
            extra_fields["is_staff"] = True
            extra_fields["is_superuser"] = False
        else:
            extra_fields["is_staff"] = False
            extra_fields["is_superuser"] = False

        user = self.model(username=username, email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, username, email=None, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("user_type", "admin")

        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True.")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True.")

        return self.create_user(username, email, password, **extra_fields)

    def create_staffuser(self, username, email=None, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", False)
        extra_fields.setdefault("user_type", "staff")
        return self.create_user(username, email, password, **extra_fields)


class CustomUser(AbstractUser):
    class UserType(models.TextChoices):
        USER = "user", "User"
        PREMIUM = "premium", "Premium"
        STAFF = "staff", "Staff"
        ADMIN = "admin", "Admin"

    user_type = models.CharField(
        max_length=10, choices=UserType.choices, default=UserType.USER
    )
    email = models.EmailField(unique=True, blank=False, null=False)
    birthday = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    modified_at = models.DateTimeField(null=True, blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    active = models.BooleanField(default=True)

    objects = CustomUserManager()

    def is_at_least(self, level: str) -> bool:
        hierarchy = ["user", "premium", "staff", "admin"]
        return hierarchy.index(self.user_type) >= hierarchy.index(level)

    def __str__(self):
        return f"{self.username} ({self.user_type})"

    from django.db import models


class Driver(models.Model):
    first_name = models.CharField(max_length=50)
    last_name = models.CharField(max_length=50)
    number = models.PositiveSmallIntegerField(null=True, blank=True)
    short_name = models.CharField(max_length=3)
    team = models.ForeignKey("Team", on_delete=models.CASCADE)
    season = models.PositiveSmallIntegerField()
    api_id = models.CharField(max_length=50, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    modified_at = models.DateTimeField(auto_now=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    active = models.BooleanField(default=True)
    is_valid = models.BooleanField(default=True)

    def __str__(self):
        driver_number = self.number if self.number is not None else "?"
        return (
            f"{self.first_name} {self.last_name} ({driver_number}) - {self.short_name}"
        )

    class Meta:
        ordering = [
            "team__name",
            "first_name",
        ]  # serve a far tornare sempre i piloti in ordine alfabetico, raggruppati per squadra
        unique_together = ("number", "season")


class Team(models.Model):
    name = models.CharField(max_length=50)
    short_name = models.CharField(max_length=3)
    api_id = models.CharField(max_length=50, unique=True)
    nationality = models.CharField(max_length=50)
    created_at = models.DateTimeField(auto_now_add=True)
    modified_at = models.DateTimeField(auto_now=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    active = models.BooleanField(default=True)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ["name"]  # serve a far tornare sempre i piloti in ordine alfabetico


class Circuit(models.Model):
    name = models.CharField(max_length=100)
    country = models.CharField(max_length=50)
    location = models.CharField(max_length=100)
    api_id = models.CharField(max_length=50, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    modified_at = models.DateTimeField(auto_now=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ["name"]


class Weekend(models.Model):
    WEEKEND_TYPES = [("regular", "Regular Weekend"), ("sprint", "Sprint Weekend")]

    circuit = models.ForeignKey(Circuit, on_delete=models.CASCADE)
    event_name = models.CharField(max_length=100)
    round_number = models.PositiveSmallIntegerField(null=False)
    season = models.PositiveSmallIntegerField(null=False)
    weekend_type = models.CharField(
        max_length=20, choices=WEEKEND_TYPES, default="regular"
    )
    fp1_start = models.DateTimeField(null=True, blank=True)
    fp2_start = models.DateTimeField(null=True, blank=True)
    fp3_start = models.DateTimeField(null=True, blank=True)
    sprint_start = models.DateTimeField(null=True, blank=True)
    sprint_qualifying_start = models.DateTimeField(null=True, blank=True)
    qualifying_start = models.DateTimeField(null=True, blank=True)
    race_start = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    modified_at = models.DateTimeField(auto_now=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.event_name} - {self.season} (Round:{self.round_number})"

    class Meta:
        ordering = ["season", "round_number"]
        unique_together = ("season", "round_number")


class WeekendParticipant(models.Model):
    weekend = models.ForeignKey(
        Weekend, on_delete=models.CASCADE, related_name="participants"
    )
    driver = models.ForeignKey(
        Driver, on_delete=models.CASCADE, related_name="driver_participations"
    )
    team = models.ForeignKey(
        Team, on_delete=models.CASCADE, related_name="team_participations"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    modified_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.weekend} - {self.driver.short_name} ({self.team.short_name})"

    class Meta:
        unique_together = ("weekend", "driver")
        ordering = ["weekend__round_number", "driver__short_name"]


class Event(models.Model):
    weekend = models.ForeignKey(
        Weekend, on_delete=models.CASCADE, related_name="%(class)ss"
    )

    class Meta:
        abstract = True


class Race(Event):
    TYPES = [("regular", "Regular Race"), ("sprint", "Sprint Race")]

    type = models.CharField(max_length=20, choices=TYPES, default="regular")

    def __str__(self):
        try:
            weekend_label = str(self.weekend)
        except ObjectDoesNotExist:
            # Defensive fallback for dangling FK rows in non-constrained DBs.
            weekend_label = f"Weekend #{self.weekend_id}"
        return f"{weekend_label} - {self.type}"

    class Meta:
        ordering = ["weekend__round_number", "-type"]
        unique_together = ("weekend", "type")


class Qualifying(Event):
    TYPES = [
        ("regular", "Regular Race Qualifying"),
        ("sprint", "Sprint Race Qualifying"),
    ]

    type = models.CharField(max_length=20, choices=TYPES, default="regular")

    def __str__(self):
        try:
            weekend_label = str(self.weekend)
        except ObjectDoesNotExist:
            # Defensive fallback for dangling FK rows in non-constrained DBs.
            weekend_label = f"Weekend #{self.weekend_id}"
        return f"{weekend_label} - {self.type}"

    class Meta:
        ordering = ["weekend__round_number", "-type"]
        unique_together = ("weekend", "type")


class RaceResult(models.Model):
    STATUS_CHOICES = [
        ("Finished", "Finished"),
        ("Retired", "Did Not Finish"),
        ("Lapped", "Lapped"),
        ("Disqualified", "Disqualified"),
        ("Did not start", "DNS"),
    ]

    race = models.ForeignKey("Race", on_delete=models.CASCADE, related_name="entries")
    driver = models.ForeignKey("Driver", on_delete=models.CASCADE)
    position = models.IntegerField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES)
    starting_grid = models.IntegerField(null=True, blank=True)
    points = models.IntegerField(default=0)
    best_lap = models.SmallIntegerField(null=True, blank=True)
    fast_lap = models.DurationField(null=True, blank=True)

    def __str__(self):
        return f"{self.race} - {self.driver.short_name} (P{self.position})"

    class Meta:
        unique_together = ("race", "driver")
        ordering = ["race", "position"]


class RaceStartingGrid(models.Model):
    """Official starting grid (penalties included), used for driver costs."""

    race = models.ForeignKey(
        "Race", on_delete=models.CASCADE, related_name="starting_grid"
    )
    driver = models.ForeignKey("Driver", on_delete=models.CASCADE)
    position = models.PositiveSmallIntegerField()

    def __str__(self):
        return f"{self.race} - {self.driver.short_name} (P{self.position})"

    class Meta:
        unique_together = ("race", "driver")
        ordering = ["race", "position"]


class QualifyingResult(models.Model):
    qualifying = models.ForeignKey(
        "Qualifying", on_delete=models.CASCADE, related_name="qualifying_entries"
    )
    driver = models.ForeignKey("Driver", on_delete=models.CASCADE)

    q1_position = models.PositiveSmallIntegerField(null=True, blank=True)
    q1_time = models.DurationField(null=True, blank=True)

    q2_position = models.PositiveSmallIntegerField(null=True, blank=True)
    q2_time = models.DurationField(null=True, blank=True)

    q3_position = models.PositiveSmallIntegerField(null=True, blank=True)
    q3_time = models.DurationField(null=True, blank=True)

    best_lap = models.DurationField(null=True, blank=True)
    position = models.PositiveSmallIntegerField(null=True, blank=True)

    def __str__(self):
        return f"{self.qualifying} - {self.driver.short_name} ({self.position})"

    class Meta:
        unique_together = ("qualifying", "driver")
        ordering = ["qualifying", "position"]


class DriverStanding(models.Model):
    weekend = models.ForeignKey(
        Weekend, on_delete=models.CASCADE, related_name="driver_standings"
    )
    driver = models.ForeignKey(
        Driver, on_delete=models.CASCADE, related_name="standings"
    )
    position = models.PositiveSmallIntegerField()
    points = models.PositiveIntegerField(default=0)
    wins = models.PositiveSmallIntegerField(default=0)
    podiums = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.weekend} - {self.driver.short_name} (P{self.position}, {self.points} pts)"

    class Meta:
        unique_together = ("weekend", "driver")
        ordering = ["weekend__season", "weekend__round_number", "position"]
        indexes = [
            models.Index(fields=["weekend", "position"]),
            models.Index(fields=["driver", "weekend"]),
        ]


class Championship(models.Model):
    name = models.CharField(max_length=100)
    year = models.IntegerField()
    active = models.BooleanField(default=True)
    is_private = models.BooleanField(default=True)
    # Cancelled Grand Prix already taken from the players' credits (#161)
    cancelled_gp_applied = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    def starting_credit(self):
        """Credits of a new player: the season budget net of the cancelled GP (#161)."""
        # Local import: the services package imports the models
        from fantaApp.services import rules

        return rules.STARTING_CREDIT - rules.CANCELLED_GP_CREDIT * self.cancelled_gp_applied

    def clean(self):
        if not self.pk:
            return  # evita di validare se il campionato non è ancora stato salvato

        if not self.managers.exists():
            raise ValidationError("The championship must have at least one manager")

        if not self.leagues.exists():
            raise ValidationError("The championship must have at least one league")

    class Meta:
        unique_together = [("name", "year")]

    def __str__(self):
        return f"{self.name} ({self.year})"


class League(models.Model):
    championship = models.ForeignKey(
        Championship, on_delete=models.CASCADE, related_name="leagues"
    )
    name = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)

    def clean(self):
        if not self.championship:
            raise ValidationError("A league must be inside of a championship")

    def __str__(self):
        return f"{self.name} - {self.championship.name}"


class ChampionshipPlayer(models.Model):
    user = models.ForeignKey(CustomUser, on_delete=models.CASCADE)
    championship = models.ForeignKey(
        Championship, on_delete=models.PROTECT, related_name="participants"
    )
    league = models.ForeignKey(
        League, on_delete=models.PROTECT, related_name="participants"
    )
    player_name = models.CharField(max_length=50)
    # Empty on creation: save() fills it with the championship starting credit
    available_credit = models.IntegerField(blank=True)
    # Race whose choice took the balance below zero: the last outbrake, once per season (#341)
    last_outbrake_race = models.ForeignKey(
        "Race", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    total_score = models.IntegerField(default=0)
    joined_at = models.DateTimeField(auto_now_add=True)

    def clean(self):
        if (
            ChampionshipPlayer.objects.filter(
                championship=self.championship, player_name=self.player_name
            )
            .exclude(pk=self.pk)
            .exists()
        ):
            raise ValidationError("Player Name alredy taken in this championship")

    def save(self, *args, **kwargs):
        if self.available_credit is None:
            self.available_credit = self.championship.starting_credit()
        super().save(*args, **kwargs)

    class Meta:
        unique_together = [("user", "championship"), ("player_name", "championship")]

    def __str__(self):
        league = f" - {self.league.name}" if self.league else ""
        return f"{self.player_name} ({self.user.username}) in {self.championship.name}{league}"


class ChampionshipManager(models.Model):
    user = models.ForeignKey(CustomUser, on_delete=models.CASCADE)
    championship = models.ForeignKey(
        Championship, on_delete=models.CASCADE, related_name="managers"
    )
    appointed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("user", "championship")

    def __str__(self):
        return f"{self.user.username} manager of {self.championship.name}"


class ChampionshipJoinRequest(models.Model):
    """A user's request to join a private championship (#75).

    The player only picks a player name; the league is chosen by the manager
    when approving, so it is not stored here. Create and decide requests
    through services/join_requests.py, not directly.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"

    user = models.ForeignKey(CustomUser, on_delete=models.CASCADE)
    championship = models.ForeignKey(
        Championship, on_delete=models.CASCADE, related_name="join_requests"
    )
    player_name = models.CharField(max_length=50)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.PENDING
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            # Only one open request per user and championship; rejected ones
            # stay as history, so a user can ask again after a rejection.
            models.UniqueConstraint(
                fields=["user", "championship"],
                condition=models.Q(status="pending"),
                name="unique_pending_join_request",
            ),
        ]
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.player_name} ({self.user.username}) → {self.championship.name}: {self.status}"


class AbstractPlayerChoice(models.Model):
    """Base comune: tiene traccia di chi sceglie cosa."""

    player = models.ForeignKey(ChampionshipPlayer, on_delete=models.CASCADE)
    driver = models.ForeignKey(Driver, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True
        indexes = [models.Index(fields=["player", "driver"])]


class PlayerQualifyingChoice(AbstractPlayerChoice):
    qualifying = models.ForeignKey(Qualifying, on_delete=models.CASCADE)

    class Meta(AbstractPlayerChoice.Meta):
        unique_together = [("player", "qualifying")]


class PlayerQualifyingPenalty(models.Model):
    """No regular qualifying choice before the start, non-sprint weekend (D.1.a.2, #153)."""

    player = models.ForeignKey(ChampionshipPlayer, on_delete=models.CASCADE)
    qualifying = models.ForeignKey(Qualifying, on_delete=models.CASCADE)
    # From the third missed choice: best classified driver still available to the
    # player, marked as used for the rest of the season without giving its bonus
    burned_driver = models.ForeignKey(
        Driver, on_delete=models.PROTECT, null=True, blank=True
    )
    # Credits taken from the player right after the qualifying, apart from the
    # Grand Prix choice: the pupillo and the discounts never offset it
    credit_charged = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [("player", "qualifying")]


class PlayerQualifyingMultiChoice(AbstractPlayerChoice):
    qualifying = models.ForeignKey(Qualifying, on_delete=models.CASCADE)

    SELECTION_SLOTS = [
        ("q1_pass", "Pass Q1"),
        ("q2_pass", "Pass Q2"),
        ("q3_top3", "Q3 - Top-3"),
    ]
    selection_slot = models.CharField(max_length=8, choices=SELECTION_SLOTS)

    class Meta(AbstractPlayerChoice.Meta):
        unique_together = [("player", "qualifying", "driver")]


class PlayerSprintQualifyingChoice(AbstractPlayerChoice):
    qualifying = models.ForeignKey(Qualifying, on_delete=models.CASCADE)

    SELECTION_SLOTS = [
        ("sq1", "Out in SQ1"),
        ("sq2", "Out in SQ2"),
        ("sq3", "SQ3 (6-10)"),
    ]
    selection_slot = models.CharField(
        max_length=3,
        choices=SELECTION_SLOTS,
    )

    class Meta(AbstractPlayerChoice.Meta):
        unique_together = [("player", "qualifying", "selection_slot")]


class PlayerRaceChoice(AbstractPlayerChoice):
    race = models.ForeignKey(Race, on_delete=models.CASCADE)
    spent_amount = models.PositiveIntegerField()
    credit_applied = models.BooleanField(default=False)
    is_pupillo = models.BooleanField(default=False)

    class Meta(AbstractPlayerChoice.Meta):
        unique_together = [("player", "race", "driver")]


class PlayerRaceResult(models.Model):
    player = models.ForeignKey(ChampionshipPlayer, on_delete=models.CASCADE)
    race = models.ForeignKey(Race, on_delete=models.CASCADE)
    credit_spent = models.PositiveIntegerField()
    fia_points = models.PositiveIntegerField()
    point_multiplier = models.FloatField(default=1.0)
    point_modifier = models.PositiveIntegerField(default=0)
    total_points = models.FloatField()
    # No Grand Prix choice before the start: penalty result (#154)
    missed_choice = models.BooleanField(default=False)
    calculated_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("player", "race")]
        indexes = [
            models.Index(fields=["player", "-calculated_at"]),
            models.Index(fields=["race", "total_points"]),
        ]

    def __str__(self):
        return (
            f"{self.player.player_name} - {self.race.weekend}: {self.total_points} pts"
        )


class PlayerQualifyingResult(models.Model):
    """Qualifying points (∂) of a player for a qualifying (D.1.d, #166).

    Saved when the qualifying results are processed, only for the players who
    chose: a missed choice is worth 0 ∂ and has no row.
    """

    player = models.ForeignKey(ChampionshipPlayer, on_delete=models.CASCADE)
    qualifying = models.ForeignKey(Qualifying, on_delete=models.CASCADE)
    qualifying_points = models.PositiveIntegerField()
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("player", "qualifying")]

    def __str__(self):
        return f"{self.player.player_name} - {self.qualifying}: {self.qualifying_points} ∂"


class Status(models.TextChoices):
    PENDING = "pending", "Pending"
    WAITING_FOR_RESULTS = "waiting_for_results", "Waiting for results"
    PROCESSED = "processed", "Processed"
    ERROR = "error", "Error"


class EventProcessingStatus(models.Model):
    race = models.OneToOneField(
        Race,
        on_delete=models.CASCADE,
        null=True,
        related_name="processing_status",
    )
    qualifying = models.OneToOneField(
        Qualifying,
        on_delete=models.CASCADE,
        null=True,
        related_name="processing_status",
    )

    status = models.CharField(
        max_length=30,
        choices=Status.choices,
        default=Status.PENDING,
    )

    eligible_after = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    last_attempt_at = models.DateTimeField(null=True)
    last_error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    modified_at = models.DateTimeField(auto_now=True)

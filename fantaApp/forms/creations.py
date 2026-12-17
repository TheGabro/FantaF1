from django import forms
from ..models import CustomUser, Championship, League, ChampionshipPlayer
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.contrib.auth import authenticate
from django.contrib.auth import get_user_model
from django.contrib.auth import password_validation
from django.forms import inlineformset_factory
from django.utils import translation

from ..services.enrollment import new_championship_year


def password_rules():
    """Regole dei validatori di AUTH_PASSWORD_VALIDATORS, in italiano.

    Il sito gira in inglese e solo i template passano all'italiano (#91), ma
    questi testi sono tradotti appena chiamati: si forza l'italiano qui. Con il
    multilingua (#112) "it" diventa la lingua dell'utente.
    """
    with translation.override("it"):
        return password_validation.password_validators_help_texts()


class CustomUserRegistrationForm(forms.ModelForm):
    password = forms.CharField(
        label="Password",
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )
    password2 = forms.CharField(
        label="Ripeti la password",
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    class Meta:
        model = CustomUser
        fields = ["username", "email"]
        labels = {"username": "Username", "email": "Email"}
        help_texts = {
            "username": "Lo usi per accedere ed è il tuo nome di partenza nei campionati: "
            "in ognuno puoi sceglierne un altro. Lettere, cifre e @ . + - _, "
            "fino a 150 caratteri.",
            "email": "La usi per accedere e, più avanti, per recuperare la password.",
        }
        widgets = {
            "username": forms.TextInput(attrs={"autocomplete": "username"}),
            "email": forms.EmailInput(attrs={"autocomplete": "email"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Il testo d'aiuto (per la password, le regole) viene letto dagli screen reader.
        for name in ("username", "email", "password"):
            self.fields[name].widget.attrs["aria-describedby"] = f"id_{name}_help"

    def clean_username(self):
        username = self.cleaned_data.get("username")
        if CustomUser.objects.filter(username=username).exists():
            raise ValidationError("Questo username è già in uso.")
        return username

    def clean_email(self):
        email = self.cleaned_data.get("email")
        if CustomUser.objects.filter(email=email).exists():
            raise forms.ValidationError("Questa email è già registrata.")
        return email

    def clean(self):
        cleaned_data = super().clean()
        p1 = cleaned_data.get("password")
        p2 = cleaned_data.get("password2")
        if p1 and p2 and p1 != p2:
            raise ValidationError("Le due password non corrispondono.")
        if p1:
            # Utente provvisorio: serve al controllo "troppo simile a username/email".
            user = CustomUser(
                username=cleaned_data.get("username") or "",
                email=cleaned_data.get("email") or "",
            )
            try:
                with translation.override("it"):
                    password_validation.validate_password(p1, user)
            except ValidationError as error:
                self.add_error("password", error)
        return cleaned_data

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data["password"])
        if commit:
            user.save()
        return user


class GoogleSignupForm(forms.ModelForm):
    """Sign-up with Google (#363): email and name come from Google, the user
    only picks the username."""

    class Meta:
        model = CustomUser
        fields = ["username"]
        labels = {"username": "Username"}
        help_texts = {
            "username": "È il tuo nome di partenza nei campionati: in ognuno puoi "
            "sceglierne un altro. Lettere, cifre e @ . + - _, fino a 150 caratteri."
        }
        widgets = {
            "username": forms.TextInput(
                attrs={"autocomplete": "username", "aria-describedby": "id_username_help"}
            )
        }

    clean_username = CustomUserRegistrationForm.clean_username


class UsernameOrEmailAuthenticationForm(forms.Form):
    identifier = forms.CharField(
        label="Username o email",
        widget=forms.TextInput(attrs={"autocomplete": "username", "autofocus": True}),
    )
    password = forms.CharField(
        label="Password",
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )

    # Un solo messaggio per utente inesistente e password errata: così la pagina
    # non rivela quali username o email sono registrati.
    INVALID_LOGIN = "Username, email o password non corretti."

    def clean(self):
        cleaned_data = super().clean()
        identifier = cleaned_data.get("identifier")
        password = cleaned_data.get("password")

        UserModel = get_user_model()

        try:
            user = UserModel.objects.get(email=identifier)
        except UserModel.DoesNotExist:
            try:
                user = UserModel.objects.get(username=identifier)
            except UserModel.DoesNotExist:
                raise ValidationError(self.INVALID_LOGIN)

        self.user = authenticate(username=user.username, password=password)
        if self.user is None:
            raise ValidationError(self.INVALID_LOGIN)

        return cleaned_data

    def get_user(self):
        return self.user


class ChampionshipForm(forms.ModelForm):
    # Disabled: the server decides the season, a posted year is ignored (#394)
    year = forms.IntegerField(disabled=True, initial=new_championship_year)

    join_as_player = forms.BooleanField(
        label="Partecipo anch'io come giocatore",
        required=False,
        initial=True,
    )
    player_name = forms.CharField(
        label="Il tuo nome giocatore",
        max_length=50,
        required=False,
    )
    
    # Le leghe nascono nella stessa richiesta: al render non esistono ancora e
    # una tendina legata al database è impossibile. Si sceglie per posizione e
    # le opzioni le popola il JavaScript dai nomi lega digitati; la view valida
    # l'indice contro le leghe davvero create.
    player_league_index = forms.IntegerField(
        label="La tua lega",
        required=False,
        min_value=0,
        widget=forms.Select(choices=[]),
    )

    class Meta:
        model = Championship
        fields = ["name", "year", "is_private"]
        is_private = {"is_private": "Campionato privato"}
        help_texts = {
            "name": "Il nome del campionato, visibile a tutti. Non puoi cambiarlo in seguito"
            , "is_private": "Se privato, si entra su richiesta: un manager accetta e sceglie la lega. Non puoi cambiarlo in seguito."
        }
        labels = {
            "name": "Nome del campionato",
            "is_private": "Campionato privato"
        }
        # Il vincolo nome + anno sta nel modello (unique_together): qui solo il
        # testo, così l'errore compare una volta sola e in italiano (#157).
        error_messages = {
            NON_FIELD_ERRORS: {
                "unique_together": "Questo nome per il campionato è già in uso in questa stagione"
            }
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        if user is not None:
            self.fields["player_name"].initial = user.username

    def clean(self):
        cleaned_data = super().clean()

        # Nome giocatore lasciato vuoto: si usa lo username. Il campionato è
        # appena nato, quindi nessun altro nome può ancora essere occupato.
        if cleaned_data.get("join_as_player") and not cleaned_data.get("player_name"):
            if self.user is None:
                raise ValidationError("Indica il nome con cui vuoi giocare.")
            cleaned_data["player_name"] = self.user.username

        return cleaned_data


class LeagueForm(forms.ModelForm):
    class Meta:
        model = League
        fields = ["name"]


LeagueFormSet = inlineformset_factory(
    Championship,
    League,
    form=LeagueForm,
    # extra=2,  # default: due leghe (F1 e DFA)
    can_delete=False,
)


class ChampionshipPlayerForm(forms.ModelForm):
    """Iscrizione a un campionato esistente.

    Il campionato non è un campo del form: lo fissa la view leggendolo dall'URL.
    Esporlo come tendina permetteva di iscriversi a un campionato diverso da
    quello aperto, e di scegliere una lega appartenente a un altro campionato.
    """

    class Meta:
        model = ChampionshipPlayer
        fields = ["player_name", "league"]
        labels = {
            "player_name": "Il tuo nome giocatore",
            "league": "Lega",
        }

    def __init__(self, *args, championship=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.championship = championship
        # Va messo sull'istanza subito: la validazione del ModelForm chiama
        # ChampionshipPlayer.clean(), che legge self.championship e senza questo
        # solleva RelatedObjectDoesNotExist invece di validare.
        self.instance.championship = championship

        leagues = (
            League.objects.filter(championship=championship).order_by("id")
            if championship is not None
            else League.objects.none()
        )
        self.fields["league"].queryset = leagues
        self.fields["league"].empty_label = None
        # Con una lega sola non c'è niente da scegliere: si preseleziona.
        if len(leagues) == 1:
            self.fields["league"].initial = leagues[0]

    def clean_player_name(self):
        player_name = self.cleaned_data["player_name"]
        if (
            self.championship is not None
            and ChampionshipPlayer.objects.filter(
                championship=self.championship,
                player_name=player_name,
            ).exists()
        ):
            raise ValidationError(
                "Questo nome giocatore è già stato usato in questo campionato."
            )
        return player_name


class JoinRequestForm(forms.Form):
    """Request to join a private championship (#50, #75): only the player name,
    the league is chosen by the manager. The checks live in services/join_requests."""

    player_name = forms.CharField(
        label="Il tuo nome giocatore",
        max_length=ChampionshipPlayer._meta.get_field("player_name").max_length,
    )

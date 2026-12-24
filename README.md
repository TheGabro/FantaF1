# FantaF1
An app for a Fanta F1 game

## Test

I test sono divisi per area in `fantaApp/tests/`: `services` (regole, costi, punteggi), `site`, `account`,
`championship` e `weekend`. Mentre si lavora basta l'area toccata; la suite completa si lancia una volta prima della PR.

```bash
python manage.py test fantaApp.tests.weekend                  # un'area
python manage.py test fantaApp.tests.championship.test_join   # un file
python manage.py test -k sprint                               # per nome
python manage.py test                                         # tutto
```

Se si toccano `models.py`, `rules.py` o `base.html`, usati da tutte le aree, conviene lanciare tutto.

`manage.py test` usa da solo `FantaF1/test_settings.py`: SQLite in memoria, mai il database di `.env`. SQLite ignora
`select_for_update`, quindi i blocchi tra richieste contemporanee non sono coperti dai test.

## Rilascio sulla VM

Sulla VM c'è un checkout per ambiente: `~/FantaF1` (`main`, produzione) e `~/FantaF1-dev` (`develop`). Il sito gira con
`docker-compose.yaml`, Airflow con `airflow/docker-compose.yaml`; ognuno legge il `.env` nella propria cartella. Caddy
(`deploy/Caddyfile`) gestisce dominio e HTTPS. Le migrazioni partono da sole all'avvio del sito, quindi si aggiorna
prima il sito e poi Airflow:

```bash
cd ~/FantaF1-dev && git pull --ff-only
docker compose up -d --build
cd airflow && docker compose up -d --build
```

Di solito non si fa a mano: il workflow `Deploy` (`.github/workflows/deploy.yml`) aggiorna dev da solo a ogni push
su `develop`; prod si avvia da GitHub (Actions → Deploy → Run workflow) o con `gh workflow run deploy.yml -f env=prod`
e aspetta l'approvazione. Il workflow lancia via ssh `deploy/release.sh`, che fa questi passi e controlla che sito e Airflow ripartano. Si ferma se il checkout ha modifiche locali e non torna mai
indietro da solo: in caso di errore il log riporta lo SHA precedente.

### Preparare il workflow di rilascio

Una volta sola.

1. Chiave dedicata, sul Mac: `ssh-keygen -t ed25519 -N '' -C fantaf1-deploy -f ~/.ssh/fantaf1_deploy`. La parte
   pubblica si aggiunge sulla VM a `~/.ssh/authorized_keys` dell'utente che possiede i checkout.
2. Secret del repository (Settings → Secrets and variables → Actions): `VM_SSH_KEY` (contenuto di
   `~/.ssh/fantaf1_deploy`), `VM_HOST` (IP pubblico della VM), `VM_USER` e `VM_KNOWN_HOSTS` (output di
   `ssh-keyscan -t ed25519 <IP>`, da confrontare con `ssh-keygen -F <IP>` in locale).
3. Environment `production` (Settings → Environments) con te tra i *Required reviewers*: la run di prod aspetta
   la tua approvazione.
4. La porta 22 della VM deve accettare connessioni dai runner di GitHub, che non hanno IP fissi (Security List di
   Oracle e firewall della VM).
5. Dev si aggiorna dal primo push su `develop` che contiene `deploy.yml`; l'avvio a mano (prod) funziona solo
   quando `deploy.yml` è su `main`, cioè dal primo rilascio che lo contiene.

### Preparare la VM

Una volta sola. Caddy si installa dal [repository ufficiale](https://caddyserver.com/docs/install#debian-ubuntu-raspbian);
servono le porte 80 e 443 aperte sia in Oracle (Security List) sia nel firewall della VM.

```bash
sudo install -m 644 deploy/Caddyfile /etc/caddy/Caddyfile   # da ripetere se il file cambia
sudo systemctl edit caddy                                   # [Service] e sotto Environment=DOMAIN=<dominio>
sudo systemctl restart caddy
```

Quando cambia il dominio si aggiornano `DOMAIN`, `ALLOWED_HOSTS` nei `.env` del sito e gli URI di reindirizzamento del
client OAuth di Google.

I log con gli indirizzi IP durano al massimo 30 giorni, come promette la pagina privacy:

```bash
sudo mkdir -p /etc/systemd/journald.conf.d
printf '[Journal]\nMaxFileSec=1day\nMaxRetentionSec=29day\n' | sudo tee /etc/systemd/journald.conf.d/retention.conf
sudo systemctl restart systemd-journald
# rsyslog tiene una sua copia: 3 file settimanali più quello in corso fanno 28 giorni (erano 35)
sudo sed -i 's/rotate 4/rotate 3/' /etc/logrotate.d/rsyslog
```

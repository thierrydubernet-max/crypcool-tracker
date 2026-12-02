# crypcool-tracker

Extraction des cours du bandeau de [crypcool.com](https://crypcool.com) (BTC, ETH, VRO en EUR)
vers des fichiers CSV (historique), et agent d'alerte envoyant un email Gmail lorsqu'un
seuil bas est franchi.

## Principe

Le bandeau du site est alimenté côté navigateur par les flux Binance :

| Actif | Calcul (identique au bandeau) |
|-------|-------------------------------|
| BTC   | paire `BTCEUR` (dernier cours, variation 24 h) |
| ETH   | paire `ETHEUR` |
| VRO   | `PAXGUSDT / EURUSDT / 31,1034768` = or au gramme en EUR |

`scraper.py` reproduit ce calcul via l'API REST publique de Binance
(`https://api.binance.com/api/v3/ticker/24hr`). Aucun compte requis.

## Installation

```bash
cd crypcool-tracker
cp config.example.json config.json   # ajuster les seuils
cp .env.example .env                 # renseigner GMAIL_ADDRESS / GMAIL_APP_PASSWORD
```

Mot de passe d'application Gmail : compte Google > Sécurité > Validation en deux étapes >
Mots de passe d'application (16 caractères, sans espaces dans le .env).

Aucune dépendance externe : Python 3.10+ standard uniquement.

## Utilisation

1. Collecte (à planifier, ex. toutes les 5 minutes) :

```bash
python3 scraper.py
# toutes les 5 min en boucle :
while true; do python3 scraper.py; sleep 300; done
```

Écrit `data/btc.csv`, `data/eth.csv`, `data/vro.csv` (colonnes :
`timestamp,price_eur,pct_24h,source`).

2. Agent d'alerte (à planifier, ex. toutes les 15 minutes) :

```bash
set -a; source .env; set +a
python3 alert_agent.py --config config.json          # envoi reel
python3 alert_agent.py --config config.json --dry-run # test sans email
```

## Seuils configurables (config.json)

Par actif, trois règles cumulables :

- `absolute_low` : alerte si le cours actuel (EUR) est inférieur ou égal à ce niveau (seuil bas) ;
- `absolute_high` : alerte si le cours actuel (EUR) est supérieur ou égal à ce niveau (seuil haut) ;
- `drop_vs_prev_day_pct` : alerte si le cours actuel baisse d'au moins ce pourcentage
  par rapport au dernier cours enregistré le jour précédent (Europe/Paris).

`resend_after_minutes` : délai minimal entre deux envois pour la même alerte et le même jour
(évite le spam ; l'état est conservé dans `state/alerts.json`).

## Planification (cron)

`run.sh` enchaîne la collecte puis l'agent (charge le `.env` si présent). Voir `crontab.example` :

```cron
*/5  * * * * /chemin/vers/crypcool-tracker/run.sh >> /chemin/vers/crypcool-tracker/cron.log 2>&1
*/15 * * * * cd /chemin/vers/crypcool-tracker && python3 alert_agent.py --config config.json >> agent.log 2>&1
```

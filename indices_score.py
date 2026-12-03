"""
Score fondamental — indices boursiers
=======================================

Calcule un score composite par entreprise à partir de 5 ans de comptes
publiés (via yfinance), selon la méthodologie décrite dans
Methodologie_Analyse_Indices.md (synthèse Vernimmen : rentabilité
comptable, analyse du financement, coût du capital, pratique de
l'évaluation). Un seul run couvre plusieurs indices (CAC 40, DAX
aujourd'hui) : chaque entreprise de COMPANIES porte son propre champ
"index" (voir <INDICE>_COMPANIES + INDEX_NAMES) plutôt qu'un seul indice
par run.

Installation :
    pip install requests yfinance pandas
"""

import argparse
import json
import math
import os
import smtplib
import subprocess
import sys
import time
import traceback
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import parsedate_to_datetime

try:
    import yfinance as yf
except ImportError:
    yf = None

from dateutil.relativedelta import relativedelta
import pandas as pd
import requests
import trafilatura

from etf_catalog import ETF_CATALOG
from etf_score import build_etf_entry


WEIGHTS = {
    "rentabilite": 0.24,
    "structure_financiere": 0.20,
    "croissance": 0.16,
    "generation_cash": 0.12,
    "valorisation": 0.08,
    "dynamique_recente": 0.10,
    "actualite_recente": 0.10,
}

CAC40_COMPANIES = [
    {"ticker": "MC.PA", "name": "LVMH"},
    {"ticker": "TTE.PA", "name": "TotalEnergies"},
    {"ticker": "SU.PA", "name": "Schneider Electric"},
    {"ticker": "SAN.PA", "name": "Sanofi"},
    {"ticker": "BN.PA", "name": "Danone"},
    # Lot 1 d'extension CAC 40 (10 entreprises, tickers Yahoo Finance
    # vérifiés individuellement — plusieurs diffèrent du mnémonique
    # Euronext naïf + suffixe .PA, ex : STMicroelectronics/Stellantis).
    {"ticker": "AIR.PA", "name": "Airbus"},
    {"ticker": "MT.AS", "name": "ArcelorMittal", "also_indices": ["IBEX35"]},
    {"ticker": "OR.PA", "name": "L'Oréal"},
    {"ticker": "DG.PA", "name": "Vinci"},
    {"ticker": "RMS.PA", "name": "Hermès International"},
    {"ticker": "ENGI.PA", "name": "Engie"},
    {"ticker": "ORA.PA", "name": "Orange"},
    {"ticker": "STMPA.PA", "name": "STMicroelectronics", "also_indices": ["FTSEMIB"]},
    {"ticker": "STLAP.PA", "name": "Stellantis", "also_indices": ["FTSEMIB"]},
    {"ticker": "CA.PA", "name": "Carrefour"},
    # Lot 2 d'extension CAC 40 (10 entreprises), tickers Yahoo Finance
    # vérifiés individuellement comme le lot 1.
    {"ticker": "SAF.PA", "name": "Safran"},
    {"ticker": "LR.PA", "name": "Legrand"},
    {"ticker": "SGO.PA", "name": "Saint-Gobain"},
    {"ticker": "HO.PA", "name": "Thales"},
    {"ticker": "VIE.PA", "name": "Veolia Environnement"},
    {"ticker": "KER.PA", "name": "Kering"},
    {"ticker": "CAP.PA", "name": "Capgemini"},
    {"ticker": "RI.PA", "name": "Pernod Ricard"},
    {"ticker": "RNO.PA", "name": "Renault"},
    {"ticker": "ERF.PA", "name": "Eurofins Scientific"},
    # Lot 3 d'extension CAC 40 (9 entreprises).
    {"ticker": "EL.PA", "name": "EssilorLuxottica"},
    {"ticker": "PUB.PA", "name": "Publicis Groupe"},
    {"ticker": "DSY.PA", "name": "Dassault Systèmes"},
    {"ticker": "URW.PA", "name": "Unibail-Rodamco-Westfield"},
    {"ticker": "ENX.PA", "name": "Euronext"},
    {"ticker": "FGR.PA", "name": "Eiffage"},
    {"ticker": "BVI.PA", "name": "Bureau Veritas"},
    {"ticker": "EN.PA", "name": "Bouygues"},
    # Réintégrées après correction du vrai bug (voir
    # build_financial_narrative_context) : leur quarterly_financials
    # yfinance a bien 1 colonne mais sans ligne "Total Revenue" (juste des
    # lignes de nombre d'actions), ce qui levait un KeyError non rattrapé
    # et faisait échouer toute l'entreprise — pas un problème de fetch.
    {"ticker": "AI.PA", "name": "Air Liquide"},
    {"ticker": "ML.PA", "name": "Michelin"},
    {"ticker": "AC.PA", "name": "Accor"},
    # Banques et assurance (voir FINANCIAL_SECTOR_TICKERS) : méthodologie
    # adaptée (ROE, ratio de levier, P/E + P/B) plutôt que la grille
    # standard, EBITDA/EBIT étant indisponibles chez yfinance pour ces
    # entreprises. 37 entreprises au total désormais — le reliquat par
    # rapport aux 40 constituants du CAC 40 n'a pas été audité valeur par
    # valeur (composition de l'indice qui évolue dans le temps).
    {"ticker": "BNP.PA", "name": "BNP Paribas"},
    {"ticker": "GLE.PA", "name": "Société Générale"},
    {"ticker": "ACA.PA", "name": "Crédit Agricole"},
    {"ticker": "CS.PA", "name": "AXA"},
]

# Lot 1 DAX (10 entreprises, toutes non-financières — même méthode que le
# lot 1 CAC 40 : banques/assurances traitées à part dans un lot ultérieur).
# Tickers Yahoo Finance vérifiés individuellement (suffixe .DE = Xetra) ;
# VOW3/HEN3 sont les actions de préférence (Vorzugsaktien), pas un
# mnémonique inventé — c'est ce que Yahoo Finance référence réellement
# pour Volkswagen et Henkel.
DAX_COMPANIES = [
    {"ticker": "SAP.DE", "name": "SAP"},
    {"ticker": "SIE.DE", "name": "Siemens"},
    {"ticker": "DTE.DE", "name": "Deutsche Telekom"},
    {"ticker": "VOW3.DE", "name": "Volkswagen"},
    {"ticker": "MBG.DE", "name": "Mercedes-Benz Group"},
    {"ticker": "BAS.DE", "name": "BASF"},
    {"ticker": "BAYN.DE", "name": "Bayer"},
    {"ticker": "SHL.DE", "name": "Siemens Healthineers"},
    {"ticker": "ADS.DE", "name": "Adidas"},
    {"ticker": "HEN3.DE", "name": "Henkel"},
    # Lot 2 DAX (10 entreprises), tickers Yahoo Finance vérifiés
    # individuellement comme le lot 1 — attention particulière à MRK.DE
    # (Merck KGaA, l'entreprise allemande) qui ne doit pas être confondue
    # avec MRK (Merck & Co, l'entreprise américaine sur le NYSE).
    {"ticker": "DHL.DE", "name": "DHL Group"},
    {"ticker": "IFX.DE", "name": "Infineon Technologies"},
    {"ticker": "MRK.DE", "name": "Merck KGaA"},
    {"ticker": "FRE.DE", "name": "Fresenius"},
    {"ticker": "CON.DE", "name": "Continental"},
    {"ticker": "RWE.DE", "name": "RWE"},
    {"ticker": "EOAN.DE", "name": "E.ON"},
    {"ticker": "RHM.DE", "name": "Rheinmetall"},
    {"ticker": "BEI.DE", "name": "Beiersdorf"},
    {"ticker": "MTX.DE", "name": "MTU Aero Engines"},
    # Banques et assurances allemandes (voir FINANCIAL_SECTOR_TICKERS) :
    # tickers Yahoo Finance vérifiés individuellement comme le reste du DAX.
    {"ticker": "DBK.DE", "name": "Deutsche Bank"},
    {"ticker": "CBK.DE", "name": "Commerzbank"},
    {"ticker": "ALV.DE", "name": "Allianz"},
    {"ticker": "MUV2.DE", "name": "Munich Re"},
    # Lot 3 DAX (10 entreprises), tickers Yahoo Finance vérifiés
    # individuellement comme les lots précédents. Vonovia (foncière) et
    # Deutsche Börse (opérateur de marché) inclus comme entreprises
    # standards malgré un profil de bilan atypique — même traitement que
    # Unibail-Rodamco-Westfield/Euronext dans le CAC 40.
    {"ticker": "VNA.DE", "name": "Vonovia"},
    {"ticker": "DB1.DE", "name": "Deutsche Börse"},
    {"ticker": "SY1.DE", "name": "Symrise"},
    {"ticker": "ZAL.DE", "name": "Zalando"},
    {"ticker": "DTG.DE", "name": "Daimler Truck"},
    {"ticker": "QIA.DE", "name": "Qiagen"},
    {"ticker": "BNR.DE", "name": "Brenntag"},
    {"ticker": "HEI.DE", "name": "Heidelberg Materials"},
    # Lot 4 DAX (dernier lot pour compléter la couverture), tickers Yahoo
    # Finance vérifiés individuellement. Hannover Rück est une assurance
    # (voir FINANCIAL_SECTOR_TICKERS), les 4 autres sont standards.
    {"ticker": "BMW.DE", "name": "BMW"},
    {"ticker": "ENR.DE", "name": "Siemens Energy"},
    {"ticker": "G1A.DE", "name": "GEA Group"},
    {"ticker": "HNR1.DE", "name": "Hannover Rück"},
    # Mise à jour composition DAX (2026-09-08, vérifiée via Wikipedia) :
    # Porsche AG, Sartorius et Covestro sont sortis de l'indice ; Fresenius
    # Medical Care, Porsche SE et Scout24 y sont entrés. Airbus (AIR.PA),
    # également entrée dans le DAX, n'est PAS dupliquée ici : déjà suivie
    # côté CAC40 (voir CAC40_COMPANIES) — un choix explicite de
    # l'utilisateur pour éviter un double suivi/double alerte sur la même
    # entreprise. Le DAX est donc à 39/40 par ce choix, pas par erreur.
    {"ticker": "FME.DE", "name": "Fresenius Medical Care"},
    {"ticker": "PAH3.DE", "name": "Porsche SE"},
    {"ticker": "G24.DE", "name": "Scout24"},
]

# Nasdaq-100 : composition sourcée depuis Wikipédia (List of NASDAQ-100
# companies, version du 12/08/2026) et recoupée avec le classement par
# poids des positions QQQ (Invesco QQQ Trust, qui réplique le Nasdaq-100)
# via stockanalysis.com — les deux sources s'accordent sur les entrées les
# plus surprenantes (ex. SPCX/SpaceX, absente des connaissances de
# l'assistant à sa date de coupure mais confirmée par les deux sources
# indépendamment). Tickers Yahoo Finance identiques au ticker boursier US
# (pas de suffixe, contrairement à CAC40 .PA / DAX .DE).
#
# Limite assumée : contrairement à CAC40/DAX, ces tickers n'ont PAS pu
# être vérifiés un par un via yfinance pendant la construction (blocage
# SSL/réseau du sandbox local — indépendant du code, l'environnement de
# production GitHub Actions n'a jamais eu ce problème). Le garde-fou déjà
# en place (bandeau "santé" du frontend, docs/index.html, qui signale les
# tickers manquants après un run réel) sert de filet de sécurité si l'un
# d'eux s'avère invalide en production — à surveiller après le premier run.
#
# Le Nasdaq-100 exclut par construction les valeurs financières (règle de
# l'indice, pas une vérification au cas par cas comme pour CAC40/DAX) —
# voir FINANCIAL_SECTOR_TICKERS plus bas, aucune entrée Nasdaq n'y est
# ajoutée sur cette base.
NASDAQ_COMPANIES = [
    {"ticker": "ADBE", "name": "Adobe Inc."},
    {"ticker": "AMD", "name": "Advanced Micro Devices"},
    {"ticker": "ABNB", "name": "Airbnb"},
    {"ticker": "ALNY", "name": "Alnylam Pharmaceuticals"},
    {"ticker": "GOOGL", "name": "Alphabet Inc. (Classe A)", "also_indices": ["DOW"]},
    {"ticker": "GOOG", "name": "Alphabet Inc. (Classe C)"},
    {"ticker": "AMZN", "name": "Amazon", "also_indices": ["DOW"]},
    {"ticker": "AEP", "name": "American Electric Power"},
    {"ticker": "AMGN", "name": "Amgen", "also_indices": ["DOW"]},
    {"ticker": "ADI", "name": "Analog Devices"},
    {"ticker": "AAPL", "name": "Apple Inc.", "also_indices": ["DOW"]},
    {"ticker": "AMAT", "name": "Applied Materials"},
    {"ticker": "APP", "name": "AppLovin"},
    {"ticker": "ARM", "name": "Arm Holdings"},
    {"ticker": "ASML", "name": "ASML Holding"},
    {"ticker": "ALAB", "name": "Astera Labs"},
    {"ticker": "ADSK", "name": "Autodesk"},
    {"ticker": "ADP", "name": "Automatic Data Processing"},
    {"ticker": "AXON", "name": "Axon Enterprise"},
    {"ticker": "BKR", "name": "Baker Hughes"},
    {"ticker": "BKNG", "name": "Booking Holdings"},
    {"ticker": "AVGO", "name": "Broadcom"},
    {"ticker": "CDNS", "name": "Cadence Design Systems"},
    {"ticker": "CTAS", "name": "Cintas"},
    {"ticker": "CSCO", "name": "Cisco Systems", "also_indices": ["DOW"]},
    {"ticker": "CCEP", "name": "Coca-Cola Europacific Partners", "also_indices": ["FTSE"]},
    {"ticker": "CMCSA", "name": "Comcast"},
    {"ticker": "CEG", "name": "Constellation Energy"},
    {"ticker": "CPRT", "name": "Copart"},
    {"ticker": "CRWV", "name": "CoreWeave"},
    {"ticker": "COST", "name": "Costco Wholesale"},
    {"ticker": "CRWD", "name": "CrowdStrike Holdings"},
    {"ticker": "CSX", "name": "CSX Corporation"},
    {"ticker": "DDOG", "name": "Datadog"},
    {"ticker": "DXCM", "name": "DexCom"},
    {"ticker": "FANG", "name": "Diamondback Energy"},
    {"ticker": "DASH", "name": "DoorDash"},
    {"ticker": "EXC", "name": "Exelon"},
    {"ticker": "FAST", "name": "Fastenal"},
    {"ticker": "FER", "name": "Ferrovial", "also_indices": ["IBEX35"]},
    {"ticker": "FTNT", "name": "Fortinet"},
    {"ticker": "GEHC", "name": "GE HealthCare"},
    {"ticker": "GILD", "name": "Gilead Sciences"},
    {"ticker": "HONA", "name": "Honeywell Aerospace"},
    {"ticker": "HON", "name": "Honeywell Technologies", "also_indices": ["DOW"]},
    {"ticker": "IDXX", "name": "Idexx Laboratories"},
    {"ticker": "INTC", "name": "Intel"},
    {"ticker": "INTU", "name": "Intuit"},
    {"ticker": "ISRG", "name": "Intuitive Surgical"},
    {"ticker": "KDP", "name": "Keurig Dr Pepper"},
    {"ticker": "KLAC", "name": "KLA Corporation"},
    {"ticker": "KHC", "name": "Kraft Heinz"},
    {"ticker": "LRCX", "name": "Lam Research"},
    {"ticker": "LIN", "name": "Linde plc"},
    {"ticker": "LITE", "name": "Lumentum Holdings"},
    {"ticker": "MAR", "name": "Marriott International"},
    {"ticker": "MRVL", "name": "Marvell Technology"},
    {"ticker": "MELI", "name": "MercadoLibre"},
    {"ticker": "META", "name": "Meta Platforms"},
    {"ticker": "MCHP", "name": "Microchip Technology"},
    {"ticker": "MU", "name": "Micron Technology"},
    {"ticker": "MSFT", "name": "Microsoft", "also_indices": ["DOW"]},
    {"ticker": "MSTR", "name": "MicroStrategy (Strategy)"},
    {"ticker": "MDLZ", "name": "Mondelez International"},
    {"ticker": "MPWR", "name": "Monolithic Power Systems"},
    {"ticker": "MNST", "name": "Monster Beverage"},
    {"ticker": "NBIS", "name": "Nebius Group"},
    {"ticker": "NFLX", "name": "Netflix"},
    {"ticker": "NVDA", "name": "Nvidia", "also_indices": ["DOW"]},
    {"ticker": "NXPI", "name": "NXP Semiconductors"},
    {"ticker": "ORLY", "name": "O'Reilly Automotive"},
    {"ticker": "ODFL", "name": "Old Dominion Freight Line"},
    {"ticker": "PCAR", "name": "Paccar"},
    {"ticker": "PLTR", "name": "Palantir Technologies"},
    {"ticker": "PANW", "name": "Palo Alto Networks"},
    {"ticker": "PAYX", "name": "Paychex"},
    {"ticker": "PYPL", "name": "PayPal Holdings"},
    {"ticker": "PDD", "name": "PDD Holdings"},
    {"ticker": "PEP", "name": "PepsiCo"},
    {"ticker": "QCOM", "name": "Qualcomm"},
    {"ticker": "REGN", "name": "Regeneron Pharmaceuticals"},
    {"ticker": "RKLB", "name": "Rocket Lab"},
    {"ticker": "ROP", "name": "Roper Technologies"},
    {"ticker": "ROST", "name": "Ross Stores"},
    {"ticker": "SNDK", "name": "Sandisk"},
    {"ticker": "STX", "name": "Seagate Technology"},
    {"ticker": "SHOP", "name": "Shopify"},
    {"ticker": "SPCX", "name": "Space Exploration Technologies (SpaceX)"},
    {"ticker": "SBUX", "name": "Starbucks"},
    {"ticker": "SNPS", "name": "Synopsys"},
    {"ticker": "TMUS", "name": "T-Mobile US"},
    {"ticker": "TTWO", "name": "Take-Two Interactive"},
    {"ticker": "TER", "name": "Teradyne"},
    {"ticker": "TSLA", "name": "Tesla"},
    {"ticker": "TXN", "name": "Texas Instruments"},
    {"ticker": "TRI", "name": "Thomson Reuters"},
    {"ticker": "VRTX", "name": "Vertex Pharmaceuticals"},
    {"ticker": "WMT", "name": "Walmart", "also_indices": ["DOW"]},
    {"ticker": "WBD", "name": "Warner Bros. Discovery"},
    {"ticker": "WDC", "name": "Western Digital"},
    {"ticker": "WDAY", "name": "Workday"},
    {"ticker": "XEL", "name": "Xcel Energy"},
]

# Dow Jones Industrial Average : 30 composants (source Wikipedia,
# 2026-08-16 — Alphabet (GOOGL) a remplacé Verizon (VZ) dans l'indice le
# 2026-06-29, confirmé via le communiqué S&P Global ; ne pas réintroduire
# VZ par erreur en pensant combler un oubli), 9 d'entre eux déjà suivis
# côté NASDAQ_COMPANIES (Alphabet, Amazon, Amgen, Apple, Cisco, Honeywell
# Technologies, Microsoft, Nvidia, Walmart — tous cotés Nasdaq et déjà
# membres du Nasdaq-100) — PAS dupliqués ici, même choix déjà fait pour
# le chevauchement CAC40/DAX (voir plus haut). Le Dow est donc à 21/30
# par ce choix, pas par erreur. Les 21 restantes sont toutes cotées au
# NYSE (aucune exception parmi elles) — d'où un seul préfixe NYSE: côté
# frontend pour cet indice, comme pour les autres (pas besoin d'un
# mapping par entreprise).
DOW_COMPANIES = [
    {"ticker": "MMM", "name": "3M"},
    {"ticker": "AXP", "name": "American Express"},
    {"ticker": "BA", "name": "Boeing"},
    {"ticker": "CAT", "name": "Caterpillar"},
    {"ticker": "CVX", "name": "Chevron"},
    {"ticker": "KO", "name": "Coca-Cola"},
    {"ticker": "DIS", "name": "Walt Disney"},
    {"ticker": "GS", "name": "Goldman Sachs"},
    {"ticker": "HD", "name": "Home Depot"},
    {"ticker": "IBM", "name": "IBM"},
    {"ticker": "JNJ", "name": "Johnson & Johnson"},
    {"ticker": "JPM", "name": "JPMorgan Chase"},
    {"ticker": "MCD", "name": "McDonald's"},
    {"ticker": "MRK", "name": "Merck"},
    {"ticker": "NKE", "name": "Nike"},
    {"ticker": "PG", "name": "Procter & Gamble"},
    {"ticker": "CRM", "name": "Salesforce"},
    {"ticker": "SHW", "name": "Sherwin-Williams"},
    {"ticker": "TRV", "name": "Travelers"},
    {"ticker": "UNH", "name": "UnitedHealth Group"},
    {"ticker": "V", "name": "Visa"},
]

# FTSE 100 (London Stock Exchange) — 99/100 constituants réels : Coca-Cola
# Europacific Partners (CCEP) est un constituant FTSE 100 mais n'est pas
# dupliquée ici, déjà suivie dans NASDAQ_COMPANIES avec
# also_indices=["FTSE"] (même convention que Airbus CAC40/DAX et les 9
# chevauchements NASDAQ/DOW). Sourcé le 2026-09-12 via Wikipédia (version
# au 19/06/2026) + recoupement iShares ISF/topforeignstocks — voir
# docs/superpowers/ftse100-research-report.md pour le détail complet des
# sources et la confiance par ticker.
FTSE_COMPANIES = [
    {"ticker": "III.L", "name": "3i Group"},
    {"ticker": "ABDN.L", "name": "Aberdeen Group"},
    {"ticker": "ADM.L", "name": "Admiral Group"},
    {"ticker": "AAF.L", "name": "Airtel Africa"},
    {"ticker": "ALW.L", "name": "Alliance Witan"},
    {"ticker": "AAL.L", "name": "Anglo American"},
    {"ticker": "ANTO.L", "name": "Antofagasta"},
    {"ticker": "ABF.L", "name": "Associated British Foods"},
    {"ticker": "AZN.L", "name": "AstraZeneca"},
    {"ticker": "AUTO.L", "name": "Auto Trader Group"},
    {"ticker": "AV.L", "name": "Aviva"},
    {"ticker": "BAB.L", "name": "Babcock International"},
    {"ticker": "BA.L", "name": "BAE Systems"},
    {"ticker": "BARC.L", "name": "Barclays"},
    {"ticker": "BTRW.L", "name": "Barratt Redrow"},
    {"ticker": "BEZ.L", "name": "Beazley"},
    {"ticker": "BP.L", "name": "BP"},
    {"ticker": "BATS.L", "name": "British American Tobacco"},
    {"ticker": "BLND.L", "name": "British Land"},
    {"ticker": "BT-A.L", "name": "BT Group"},
    {"ticker": "BNZL.L", "name": "Bunzl"},
    {"ticker": "BRBY.L", "name": "Burberry Group"},
    {"ticker": "CNA.L", "name": "Centrica"},
    {"ticker": "CCH.L", "name": "Coca-Cola HBC"},
    {"ticker": "CPG.L", "name": "Compass Group"},
    {"ticker": "CCC.L", "name": "Computacenter"},
    {"ticker": "CTEC.L", "name": "Convatec Group"},
    {"ticker": "CRDA.L", "name": "Croda International"},
    {"ticker": "DCC.L", "name": "DCC"},
    {"ticker": "DGE.L", "name": "Diageo"},
    {"ticker": "DPLM.L", "name": "Diploma"},
    {"ticker": "EDV.L", "name": "Endeavour Mining"},
    {"ticker": "ENT.L", "name": "Entain"},
    {"ticker": "EXPN.L", "name": "Experian"},
    {"ticker": "FCIT.L", "name": "F&C Investment Trust"},
    {"ticker": "FRES.L", "name": "Fresnillo"},
    {"ticker": "GAW.L", "name": "Games Workshop"},
    {"ticker": "GLEN.L", "name": "Glencore"},
    {"ticker": "GSK.L", "name": "GSK"},
    {"ticker": "HLN.L", "name": "Haleon"},
    {"ticker": "HLMA.L", "name": "Halma"},
    {"ticker": "HSX.L", "name": "Hiscox"},
    {"ticker": "HWDN.L", "name": "Howden Joinery Group"},
    {"ticker": "HSBA.L", "name": "HSBC Holdings", "also_indices": ["HANGSENG"]},
    {"ticker": "ICG.L", "name": "ICG"},
    {"ticker": "IGG.L", "name": "IG Group"},
    {"ticker": "IHG.L", "name": "IHG Hotels & Resorts"},
    {"ticker": "IMI.L", "name": "IMI"},
    {"ticker": "IMB.L", "name": "Imperial Brands"},
    {"ticker": "INF.L", "name": "Informa"},
    {"ticker": "IAG.L", "name": "International Airlines Group", "also_indices": ["IBEX35"]},
    {"ticker": "ITRK.L", "name": "Intertek Group"},
    {"ticker": "INVP.L", "name": "Investec"},
    {"ticker": "JD.L", "name": "JD Sports Fashion"},
    {"ticker": "KGF.L", "name": "Kingfisher"},
    {"ticker": "LAND.L", "name": "Land Securities Group"},
    {"ticker": "LGEN.L", "name": "Legal & General"},
    {"ticker": "BGEO.L", "name": "Lion Finance Group"},
    {"ticker": "LLOY.L", "name": "Lloyds Banking Group"},
    {"ticker": "LSEG.L", "name": "London Stock Exchange Group"},
    {"ticker": "LMP.L", "name": "LondonMetric Property"},
    {"ticker": "MNG.L", "name": "M&G"},
    {"ticker": "MKS.L", "name": "Marks & Spencer Group"},
    {"ticker": "MRO.L", "name": "Melrose Industries"},
    {"ticker": "MTLN.L", "name": "Metlen Energy & Metals"},
    {"ticker": "NG.L", "name": "National Grid"},
    {"ticker": "NWG.L", "name": "NatWest Group"},
    {"ticker": "NXT.L", "name": "Next"},
    {"ticker": "PSON.L", "name": "Pearson"},
    {"ticker": "PSH.L", "name": "Pershing Square Holdings"},
    {"ticker": "PSN.L", "name": "Persimmon"},
    {"ticker": "PCT.L", "name": "Polar Capital Technology Trust"},
    {"ticker": "PRU.L", "name": "Prudential"},
    {"ticker": "RKT.L", "name": "Reckitt"},
    {"ticker": "REL.L", "name": "RELX"},
    {"ticker": "RTO.L", "name": "Rentokil Initial"},
    {"ticker": "RIO.L", "name": "Rio Tinto"},
    {"ticker": "RR.L", "name": "Rolls-Royce Holdings"},
    {"ticker": "SGE.L", "name": "Sage Group"},
    {"ticker": "SBRY.L", "name": "Sainsbury's"},
    {"ticker": "SDR.L", "name": "Schroders"},
    {"ticker": "SMT.L", "name": "Scottish Mortgage Investment Trust"},
    {"ticker": "SGRO.L", "name": "Segro"},
    {"ticker": "SVT.L", "name": "Severn Trent"},
    {"ticker": "SHEL.L", "name": "Shell plc"},
    {"ticker": "SN.L", "name": "Smith & Nephew"},
    {"ticker": "SMIN.L", "name": "Smiths Group"},
    {"ticker": "SPX.L", "name": "Spirax Group"},
    {"ticker": "SSE.L", "name": "SSE"},
    {"ticker": "STJ.L", "name": "St. James's Place"},
    {"ticker": "STAN.L", "name": "Standard Chartered"},
    {"ticker": "SDLF.L", "name": "Standard Life"},
    {"ticker": "TSCO.L", "name": "Tesco"},
    {"ticker": "BBOX.L", "name": "Tritax Big Box REIT"},
    {"ticker": "ULVR.L", "name": "Unilever"},
    {"ticker": "UU.L", "name": "United Utilities"},
    {"ticker": "VOD.L", "name": "Vodafone Group"},
    {"ticker": "WEIR.L", "name": "Weir Group"},
    {"ticker": "WTB.L", "name": "Whitbread"},
]

# SMI (SIX Swiss Exchange) — SMI cœur, 20/20 constituants, aucun
# chevauchement avec les autres indices (vérifié y compris pour les
# doubles cotations US : Alcon/Amrize/Logitech). Sourcé le 2026-09-12 via
# Wikipédia + recoupement marketscreener/iShares CSSMI — voir
# docs/superpowers/smi-research-report.md pour le détail complet. Roche
# se négocie sous "ROP.SW" depuis mars 2026, pas l'ancien "ROG.SW".
SMI_COMPANIES = [
    {"ticker": "ABBN.SW", "name": "ABB"},
    {"ticker": "ALC.SW", "name": "Alcon"},
    {"ticker": "AMRZ.SW", "name": "Amrize"},
    {"ticker": "GEBN.SW", "name": "Geberit"},
    {"ticker": "GIVN.SW", "name": "Givaudan"},
    {"ticker": "HOLN.SW", "name": "Holcim"},
    {"ticker": "KNIN.SW", "name": "Kuehne + Nagel"},
    {"ticker": "LOGN.SW", "name": "Logitech"},
    {"ticker": "LONN.SW", "name": "Lonza Group"},
    {"ticker": "NESN.SW", "name": "Nestlé"},
    {"ticker": "NOVN.SW", "name": "Novartis"},
    {"ticker": "PGHN.SW", "name": "Partners Group"},
    {"ticker": "CFR.SW", "name": "Richemont"},
    {"ticker": "ROP.SW", "name": "Roche Holding"},
    {"ticker": "SIKA.SW", "name": "Sika"},
    {"ticker": "SLHN.SW", "name": "Swiss Life Holding"},
    {"ticker": "SREN.SW", "name": "Swiss Re"},
    {"ticker": "SCMN.SW", "name": "Swisscom"},
    {"ticker": "UBSG.SW", "name": "UBS Group"},
    {"ticker": "ZURN.SW", "name": "Zurich Insurance Group"},
]

# IBEX 35 (Bolsa de Madrid) — 32/35 constituants réels : ArcelorMittal
# (MT.PA, CAC40), Ferrovial (FER, NASDAQ) et International Airlines Group
# (IAG.L, FTSE) sont déjà suivies ailleurs (also_indices=["IBEX35"] sur
# leurs entrées d'origine), pas dupliquées ici. Sourcé le 2026-09-12 via
# Wikipédia + le document officiel BME (composition figée depuis la revue
# extraordinaire du 22/07/2024) — voir
# docs/superpowers/ibex35-research-report.md pour le détail complet.
IBEX35_COMPANIES = [
    {"ticker": "ANA.MC", "name": "Acciona"},
    {"ticker": "ANE.MC", "name": "Acciona Energía"},
    {"ticker": "ACX.MC", "name": "Acerinox"},
    {"ticker": "ACS.MC", "name": "ACS"},
    {"ticker": "AENA.MC", "name": "Aena"},
    {"ticker": "AMS.MC", "name": "Amadeus IT Group"},
    {"ticker": "SAB.MC", "name": "Banco Sabadell"},
    {"ticker": "SAN.MC", "name": "Banco Santander"},
    {"ticker": "BKT.MC", "name": "Bankinter"},
    {"ticker": "BBVA.MC", "name": "BBVA"},
    {"ticker": "CABK.MC", "name": "CaixaBank"},
    {"ticker": "CLNX.MC", "name": "Cellnex Telecom"},
    {"ticker": "ENG.MC", "name": "Enagás"},
    {"ticker": "ELE.MC", "name": "Endesa"},
    {"ticker": "FDR.MC", "name": "Fluidra"},
    {"ticker": "GRF.MC", "name": "Grifols"},
    {"ticker": "IBE.MC", "name": "Iberdrola"},
    {"ticker": "ITX.MC", "name": "Inditex"},
    {"ticker": "IDR.MC", "name": "Indra Sistemas"},
    {"ticker": "COL.MC", "name": "Inmobiliaria Colonial"},
    {"ticker": "ROVI.MC", "name": "Laboratorios Rovi"},
    {"ticker": "LOG.MC", "name": "Logista"},
    {"ticker": "MAP.MC", "name": "Mapfre"},
    {"ticker": "MRL.MC", "name": "Merlin Properties"},
    {"ticker": "NTGY.MC", "name": "Naturgy"},
    {"ticker": "PUIG.MC", "name": "Puig Brands"},
    {"ticker": "RED.MC", "name": "Redeia"},
    {"ticker": "REP.MC", "name": "Repsol"},
    {"ticker": "SCYR.MC", "name": "Sacyr"},
    {"ticker": "SLR.MC", "name": "Solaria Energía y Medio Ambiente"},
    {"ticker": "TEF.MC", "name": "Telefónica"},
    {"ticker": "UNI.MC", "name": "Unicaja Banco"},
]

# FTSE MIB (Borsa Italiana / Euronext Milan) — 38/40 constituants réels :
# STMicroelectronics (STMPA.PA) et Stellantis (STLAP.PA) sont déjà suivies
# côté CAC40_COMPANIES (also_indices=["FTSEMIB"] sur leurs entrées
# d'origine), pas dupliquées ici. Ticker de l'indice benchmark
# volontairement pas un "^XXX" (FTSEMIB.MI) — seule exception à cette
# convention parmi les indices suivis, voir
# docs/superpowers/ftsemib-research-report.md. FinecoBank, Banca
# Mediolanum et Poste Italiane sont des cas limites signalés (banques
# hybrides courtage/distribution) volontairement laissés en méthodologie
# standard, pas tranchés unilatéralement.
FTSEMIB_COMPANIES = [
    {"ticker": "A2A.MI", "name": "A2A"},
    {"ticker": "AMP.MI", "name": "Amplifon"},
    {"ticker": "AVIO.MI", "name": "Avio"},
    {"ticker": "AZM.MI", "name": "Azimut Holding"},
    {"ticker": "BMED.MI", "name": "Banca Mediolanum"},
    {"ticker": "BMPS.MI", "name": "Banca Monte dei Paschi di Siena"},
    {"ticker": "BAMI.MI", "name": "Banco BPM"},
    {"ticker": "BPE.MI", "name": "BPER Banca"},
    {"ticker": "BC.MI", "name": "Brunello Cucinelli"},
    {"ticker": "BZU.MI", "name": "Buzzi"},
    {"ticker": "CPR.MI", "name": "Campari"},
    {"ticker": "DIA.MI", "name": "DiaSorin"},
    {"ticker": "ENEL.MI", "name": "Enel"},
    {"ticker": "ENI.MI", "name": "Eni"},
    {"ticker": "RACE.MI", "name": "Ferrari"},
    {"ticker": "FCT.MI", "name": "Fincantieri"},
    {"ticker": "FBK.MI", "name": "FinecoBank"},
    {"ticker": "G.MI", "name": "Generali"},
    {"ticker": "HER.MI", "name": "Hera"},
    {"ticker": "ISP.MI", "name": "Intesa Sanpaolo"},
    {"ticker": "INW.MI", "name": "INWIT"},
    {"ticker": "IG.MI", "name": "Italgas"},
    {"ticker": "IVG.MI", "name": "Iveco Group"},
    {"ticker": "LDO.MI", "name": "Leonardo"},
    {"ticker": "LTMC.MI", "name": "Lottomatica Group"},
    {"ticker": "MB.MI", "name": "Mediobanca"},
    {"ticker": "MONC.MI", "name": "Moncler"},
    {"ticker": "NEXI.MI", "name": "Nexi"},
    {"ticker": "PST.MI", "name": "Poste Italiane"},
    {"ticker": "PRY.MI", "name": "Prysmian"},
    {"ticker": "REC.MI", "name": "Recordati"},
    {"ticker": "SPM.MI", "name": "Saipem"},
    {"ticker": "SRG.MI", "name": "Snam"},
    {"ticker": "TIT.MI", "name": "Telecom Italia"},
    {"ticker": "TEN.MI", "name": "Tenaris"},
    {"ticker": "TRN.MI", "name": "Terna"},
    {"ticker": "UCG.MI", "name": "UniCredit"},
    {"ticker": "UNI.MI", "name": "Unipol"},
]

# Nikkei 225 (Tokyo Stock Exchange) — 225/225 constituants, aucun
# chevauchement avec les indices déjà suivis. Sourcé le 2026-09-12 via la
# page officielle Nikkei Indexes (source la plus autoritaire utilisée
# jusqu'ici pour un indice de ce projet), recoupée avec Wikipédia —
# Ibiden (4062.T) remplace Nidec depuis cette version, voir
# docs/superpowers/nikkei225-research-report.md pour le détail complet
# (dont un changement de composition annoncé pour le 01/10/2026, pas
# encore effectif à la date de cette recherche). 543A.T (Archion) et
# 285A.T (Kioxia Holdings) utilisent le nouveau format alphanumérique JPX,
# fonctionnent normalement avec le suffixe .T.
NIKKEI225_COMPANIES = [
    {"ticker": "6857.T", "name": "Advantest"},
    {"ticker": "8267.T", "name": "Aeon"},
    {"ticker": "5201.T", "name": "AGC"},
    {"ticker": "2802.T", "name": "Ajinomoto"},
    {"ticker": "6770.T", "name": "Alps Alpine"},
    {"ticker": "6113.T", "name": "Amada"},
    {"ticker": "9202.T", "name": "ANA Holdings"},
    {"ticker": "8304.T", "name": "Aozora Bank"},
    {"ticker": "543A.T", "name": "Archion"},
    {"ticker": "2502.T", "name": "Asahi Group Holdings"},
    {"ticker": "3407.T", "name": "Asahi Kasei"},
    {"ticker": "4503.T", "name": "Astellas Pharma"},
    {"ticker": "7832.T", "name": "Bandai Namco Holdings"},
    {"ticker": "6532.T", "name": "Baycurrent"},
    {"ticker": "5108.T", "name": "Bridgestone"},
    {"ticker": "7751.T", "name": "Canon"},
    {"ticker": "9022.T", "name": "Central Japan Railway Company"},
    {"ticker": "8331.T", "name": "Chiba Bank"},
    {"ticker": "9502.T", "name": "Chubu Electric Power"},
    {"ticker": "4519.T", "name": "Chugai Pharmaceutical"},
    {"ticker": "1721.T", "name": "Comsys Holdings"},
    {"ticker": "8253.T", "name": "Credit Saison"},
    {"ticker": "4751.T", "name": "CyberAgent"},
    {"ticker": "7912.T", "name": "Dai Nippon Printing"},
    {"ticker": "8750.T", "name": "Daiichi Life Group"},
    {"ticker": "4568.T", "name": "Daiichi Sankyo"},
    {"ticker": "6367.T", "name": "Daikin Industries"},
    {"ticker": "1925.T", "name": "Daiwa House Industry"},
    {"ticker": "8601.T", "name": "Daiwa Securities Group"},
    {"ticker": "2432.T", "name": "Dena"},
    {"ticker": "4061.T", "name": "Denka"},
    {"ticker": "6902.T", "name": "Denso"},
    {"ticker": "4324.T", "name": "Dentsu"},
    {"ticker": "6146.T", "name": "Disco"},
    {"ticker": "5714.T", "name": "Dowa Holdings"},
    {"ticker": "9020.T", "name": "East Japan Railway Company"},
    {"ticker": "6361.T", "name": "Ebara"},
    {"ticker": "4523.T", "name": "Eisai"},
    {"ticker": "5020.T", "name": "Eneos Holdings"},
    {"ticker": "6954.T", "name": "FANUC"},
    {"ticker": "9983.T", "name": "Fast Retailing"},
    {"ticker": "6504.T", "name": "Fuji Electric"},
    {"ticker": "4901.T", "name": "Fujifilm Holdings"},
    {"ticker": "5803.T", "name": "Fujikura"},
    {"ticker": "6702.T", "name": "Fujitsu"},
    {"ticker": "8354.T", "name": "Fukuoka Financial Group"},
    {"ticker": "5801.T", "name": "Furukawa Electric"},
    {"ticker": "1808.T", "name": "Haseko"},
    {"ticker": "6501.T", "name": "Hitachi"},
    {"ticker": "6305.T", "name": "Hitachi Construction Machinery"},
    {"ticker": "7267.T", "name": "Honda Motor"},
    {"ticker": "7741.T", "name": "Hoya"},
    {"ticker": "4062.T", "name": "Ibiden"},
    {"ticker": "5019.T", "name": "Idemitsu Kosan"},
    {"ticker": "7013.T", "name": "IHI"},
    {"ticker": "1605.T", "name": "Inpex"},
    {"ticker": "3099.T", "name": "Isetan Mitsukoshi Holdings"},
    {"ticker": "7202.T", "name": "Isuzu Motors"},
    {"ticker": "8001.T", "name": "Itochu"},
    {"ticker": "3086.T", "name": "J. Front Retailing"},
    {"ticker": "9201.T", "name": "Japan Airlines"},
    {"ticker": "8697.T", "name": "Japan Exchange Group"},
    {"ticker": "6178.T", "name": "Japan Post Holdings"},
    {"ticker": "5631.T", "name": "Japan Steel Works"},
    {"ticker": "2914.T", "name": "Japan Tobacco"},
    {"ticker": "5411.T", "name": "JFE Holdings"},
    {"ticker": "1963.T", "name": "JGC Holdings"},
    {"ticker": "6473.T", "name": "JTEKT"},
    {"ticker": "1812.T", "name": "Kajima"},
    {"ticker": "7004.T", "name": "Kanadevia"},
    {"ticker": "9503.T", "name": "Kansai Electric Power"},
    {"ticker": "4452.T", "name": "Kao"},
    {"ticker": "7012.T", "name": "Kawasaki Heavy Industries"},
    {"ticker": "9107.T", "name": "Kawasaki Kisen Kaisha"},
    {"ticker": "9433.T", "name": "KDDI"},
    {"ticker": "9008.T", "name": "Keio"},
    {"ticker": "9009.T", "name": "Keisei Electric Railway"},
    {"ticker": "6861.T", "name": "Keyence"},
    {"ticker": "2801.T", "name": "Kikkoman"},
    {"ticker": "285A.T", "name": "Kioxia Holdings"},
    {"ticker": "2503.T", "name": "Kirin Holdings"},
    {"ticker": "5406.T", "name": "Kobe Steel"},
    {"ticker": "6301.T", "name": "Komatsu"},
    {"ticker": "9766.T", "name": "Konami Group"},
    {"ticker": "4902.T", "name": "Konica Minolta Holdings"},
    {"ticker": "6326.T", "name": "Kubota"},
    {"ticker": "3405.T", "name": "Kuraray"},
    {"ticker": "6971.T", "name": "Kyocera"},
    {"ticker": "4151.T", "name": "Kyowa Hakko Kirin"},
    {"ticker": "6920.T", "name": "Lasertec"},
    {"ticker": "4689.T", "name": "LY"},
    {"ticker": "2413.T", "name": "M3"},
    {"ticker": "8002.T", "name": "Marubeni"},
    {"ticker": "8252.T", "name": "Marui Group"},
    {"ticker": "7261.T", "name": "Mazda Motor"},
    {"ticker": "2269.T", "name": "Meiji Holdings"},
    {"ticker": "4385.T", "name": "Mercari"},
    {"ticker": "6479.T", "name": "MinebeaMitsumi"},
    {"ticker": "4188.T", "name": "Mitsubishi Chemical Group"},
    {"ticker": "8058.T", "name": "Mitsubishi Corporation"},
    {"ticker": "6503.T", "name": "Mitsubishi Electric"},
    {"ticker": "8802.T", "name": "Mitsubishi Estate"},
    {"ticker": "7011.T", "name": "Mitsubishi Heavy Industries"},
    {"ticker": "5711.T", "name": "Mitsubishi Materials"},
    {"ticker": "7211.T", "name": "Mitsubishi Motors"},
    {"ticker": "8306.T", "name": "Mitsubishi UFJ Financial Group"},
    {"ticker": "8031.T", "name": "Mitsui & Co."},
    {"ticker": "4183.T", "name": "Mitsui Chemicals"},
    {"ticker": "8801.T", "name": "Mitsui Fudosan"},
    {"ticker": "5706.T", "name": "Mitsui Kinzoku (Mitsui Mining & Smelting)"},
    {"ticker": "9104.T", "name": "Mitsui O.S.K. Lines"},
    {"ticker": "8411.T", "name": "Mizuho Financial Group"},
    {"ticker": "8725.T", "name": "MS&AD Insurance Group"},
    {"ticker": "6981.T", "name": "Murata Manufacturing"},
    {"ticker": "6701.T", "name": "NEC"},
    {"ticker": "3659.T", "name": "Nexon"},
    {"ticker": "5333.T", "name": "NGK"},
    {"ticker": "2282.T", "name": "NH Foods"},
    {"ticker": "2871.T", "name": "Nichirei"},
    {"ticker": "7731.T", "name": "Nikon"},
    {"ticker": "7974.T", "name": "Nintendo"},
    {"ticker": "5214.T", "name": "Nippon Electric Glass"},
    {"ticker": "9147.T", "name": "Nippon Express Holdings"},
    {"ticker": "5401.T", "name": "Nippon Steel"},
    {"ticker": "9101.T", "name": "Nippon Yusen"},
    {"ticker": "4021.T", "name": "Nissan Chemical"},
    {"ticker": "7201.T", "name": "Nissan Motor"},
    {"ticker": "2002.T", "name": "Nisshin Seifun Group"},
    {"ticker": "1332.T", "name": "Nissui"},
    {"ticker": "9843.T", "name": "Nitori Holdings"},
    {"ticker": "6988.T", "name": "Nitto Denko"},
    {"ticker": "8604.T", "name": "Nomura Holdings"},
    {"ticker": "4307.T", "name": "Nomura Research Institute"},
    {"ticker": "6471.T", "name": "NSK"},
    {"ticker": "6472.T", "name": "NTN"},
    {"ticker": "9432.T", "name": "NTT"},
    {"ticker": "1802.T", "name": "Obayashi"},
    {"ticker": "9007.T", "name": "Odakyu Electric Railway"},
    {"ticker": "3861.T", "name": "Oji Holdings"},
    {"ticker": "6103.T", "name": "Okuma"},
    {"ticker": "7733.T", "name": "Olympus"},
    {"ticker": "6645.T", "name": "Omron"},
    {"ticker": "4661.T", "name": "Oriental Land"},
    {"ticker": "8591.T", "name": "Orix"},
    {"ticker": "9532.T", "name": "Osaka Gas"},
    {"ticker": "4578.T", "name": "Otsuka Holdings"},
    {"ticker": "7532.T", "name": "Pan Pacific International Holdings"},
    {"ticker": "6752.T", "name": "Panasonic Holdings"},
    {"ticker": "4755.T", "name": "Rakuten"},
    {"ticker": "6098.T", "name": "Recruit Holdings"},
    {"ticker": "6723.T", "name": "Renesas Electronics"},
    {"ticker": "8308.T", "name": "Resona Holdings"},
    {"ticker": "4004.T", "name": "Resonac"},
    {"ticker": "7752.T", "name": "Ricoh"},
    {"ticker": "6963.T", "name": "Rohm"},
    {"ticker": "7453.T", "name": "Ryohin Keikaku (Muji)"},
    {"ticker": "2501.T", "name": "Sapporo Holdings"},
    {"ticker": "7735.T", "name": "SCREEN Holdings"},
    {"ticker": "9735.T", "name": "Secom"},
    {"ticker": "6724.T", "name": "Seiko Epson"},
    {"ticker": "1928.T", "name": "Sekisui House"},
    {"ticker": "3382.T", "name": "Seven & I Holdings"},
    {"ticker": "6753.T", "name": "Sharp"},
    {"ticker": "3697.T", "name": "SHIFT"},
    {"ticker": "1803.T", "name": "Shimizu"},
    {"ticker": "4063.T", "name": "Shin-Etsu Chemical"},
    {"ticker": "4507.T", "name": "Shionogi & Co."},
    {"ticker": "4911.T", "name": "Shiseido"},
    {"ticker": "5831.T", "name": "Shizuoka Financial Group"},
    {"ticker": "6273.T", "name": "SMC"},
    {"ticker": "6526.T", "name": "Socionext"},
    {"ticker": "9434.T", "name": "SoftBank"},
    {"ticker": "9984.T", "name": "SoftBank Group"},
    {"ticker": "2768.T", "name": "Sojitz"},
    {"ticker": "8630.T", "name": "Sompo Holdings"},
    {"ticker": "6758.T", "name": "Sony Group"},
    {"ticker": "7270.T", "name": "Subaru"},
    {"ticker": "3436.T", "name": "SUMCO"},
    {"ticker": "4005.T", "name": "Sumitomo Chemical"},
    {"ticker": "8053.T", "name": "Sumitomo Corporation"},
    {"ticker": "5802.T", "name": "Sumitomo Electric Industries"},
    {"ticker": "6302.T", "name": "Sumitomo Heavy Industries"},
    {"ticker": "5713.T", "name": "Sumitomo Metal Mining"},
    {"ticker": "8316.T", "name": "Sumitomo Mitsui Financial Group"},
    {"ticker": "8309.T", "name": "Sumitomo Mitsui Trust Group"},
    {"ticker": "4506.T", "name": "Sumitomo Pharma"},
    {"ticker": "8830.T", "name": "Sumitomo Realty & Development"},
    {"ticker": "7269.T", "name": "Suzuki Motor"},
    {"ticker": "8795.T", "name": "T&D Holdings"},
    {"ticker": "5233.T", "name": "Taiheiyo Cement"},
    {"ticker": "1801.T", "name": "Taisei"},
    {"ticker": "6976.T", "name": "Taiyo Yuden"},
    {"ticker": "8233.T", "name": "Takashimaya"},
    {"ticker": "4502.T", "name": "Takeda Pharmaceutical"},
    {"ticker": "6762.T", "name": "TDK"},
    {"ticker": "3401.T", "name": "Teijin"},
    {"ticker": "4543.T", "name": "Terumo"},
    {"ticker": "9001.T", "name": "Tobu Railway"},
    {"ticker": "9602.T", "name": "Toho"},
    {"ticker": "5301.T", "name": "Tokai Carbon"},
    {"ticker": "8766.T", "name": "Tokio Marine Holdings"},
    {"ticker": "4043.T", "name": "Tokuyama"},
    {"ticker": "9501.T", "name": "Tokyo Electric Power Company Holdings"},
    {"ticker": "8035.T", "name": "Tokyo Electron"},
    {"ticker": "9531.T", "name": "Tokyo Gas"},
    {"ticker": "8804.T", "name": "Tokyo Tatemono"},
    {"ticker": "9005.T", "name": "Tokyu"},
    {"ticker": "3289.T", "name": "Tokyu Fudosan Holdings"},
    {"ticker": "7911.T", "name": "Toppan Holdings"},
    {"ticker": "3402.T", "name": "Toray Industries"},
    {"ticker": "4042.T", "name": "Tosoh"},
    {"ticker": "5332.T", "name": "Toto"},
    {"ticker": "7203.T", "name": "Toyota Motor"},
    {"ticker": "8015.T", "name": "Toyota Tsusho"},
    {"ticker": "4704.T", "name": "Trend Micro"},
    {"ticker": "4208.T", "name": "Ube Industries"},
    {"ticker": "9021.T", "name": "West Japan Railway Company"},
    {"ticker": "7951.T", "name": "Yamaha"},
    {"ticker": "7272.T", "name": "Yamaha Motor"},
    {"ticker": "9064.T", "name": "Yamato Holdings"},
    {"ticker": "6506.T", "name": "Yaskawa Electric"},
    {"ticker": "6841.T", "name": "Yokogawa Electric"},
    {"ticker": "7186.T", "name": "Yokohama Financial Group"},
    {"ticker": "5101.T", "name": "Yokohama Rubber"},
    {"ticker": "3092.T", "name": "ZOZO"},
]

# Hang Seng Index (Hong Kong Stock Exchange) — 94/95 constituants réels :
# HSBC Holdings (HSBA.L) est déjà suivie côté FTSE_COMPANIES
# (also_indices=["HANGSENG"] sur son entrée d'origine), pas dupliquée
# ici. Format ticker Yahoo = code HKEX zero-paddé sur 4 chiffres + ".HK"
# (confirmé : "700.HK" sans padding renvoie 404, "0700.HK" fonctionne).
# Devise HKD : Hong Kong n'étant pas membre de l'OCDE, aucune série FRED
# de taux long terme n'existe pour le HKD (confirmé, IRLTLT01HKM156N
# renvoie 404) — RISK_FREE_SERIES_BY_CURRENCY utilise donc le Treasury US
# (DGS10) pour le HKD, pas COST_OF_CAPITAL_PROXY (audit I7, volet 4) : le
# peg HKD/USD (currency board depuis 1983) rend le Treasury US nettement
# plus pertinent qu'un proxy générique déconnecté de tout marché réel —
# voir RISK_FREE_SERIES_BY_CURRENCY pour le détail. Sourcé le 2026-09-12
# via le communiqué officiel Hang Seng Indexes Company du 21/08/2026
# (révision effective au 07/09/2026) — voir
# docs/superpowers/hangseng-research-report.md pour le détail complet.
HANGSENG_COMPANIES = [
    {"ticker": "1299.HK", "name": "AIA Group"},
    {"ticker": "9988.HK", "name": "Alibaba Group Holding"},
    {"ticker": "0241.HK", "name": "Alibaba Health Information Technology"},
    {"ticker": "2600.HK", "name": "Aluminum Corporation of China (Chalco)"},
    {"ticker": "2020.HK", "name": "Anta Sports Products"},
    {"ticker": "9888.HK", "name": "Baidu"},
    {"ticker": "3988.HK", "name": "Bank of China"},
    {"ticker": "6160.HK", "name": "BeOne Medicines"},
    {"ticker": "2388.HK", "name": "BOC Hong Kong (Holdings)"},
    {"ticker": "1876.HK", "name": "Budweiser Brewing Company APAC"},
    {"ticker": "1211.HK", "name": "BYD Company"},
    {"ticker": "0285.HK", "name": "BYD Electronic (International)"},
    {"ticker": "0939.HK", "name": "China Construction Bank"},
    {"ticker": "1378.HK", "name": "China Hongqiao Group"},
    {"ticker": "2628.HK", "name": "China Life Insurance Company"},
    {"ticker": "2319.HK", "name": "China Mengniu Dairy"},
    {"ticker": "3968.HK", "name": "China Merchants Bank"},
    {"ticker": "0941.HK", "name": "China Mobile Limited"},
    {"ticker": "3993.HK", "name": "China Molybdenum (CMOC)"},
    {"ticker": "0688.HK", "name": "China Overseas Land & Investment"},
    {"ticker": "0291.HK", "name": "China Resources Beer (Holdings)"},
    {"ticker": "1109.HK", "name": "China Resources Land"},
    {"ticker": "1209.HK", "name": "China Resources Mixc Lifestyle Services"},
    {"ticker": "0836.HK", "name": "China Resources Power Holdings"},
    {"ticker": "1088.HK", "name": "China Shenhua Energy"},
    {"ticker": "0728.HK", "name": "China Telecom Corporation"},
    {"ticker": "0762.HK", "name": "China Unicom (Hong Kong)"},
    {"ticker": "1929.HK", "name": "Chow Tai Fook Jewellery Group"},
    {"ticker": "0267.HK", "name": "CITIC Limited"},
    {"ticker": "1113.HK", "name": "CK Asset Holdings"},
    {"ticker": "0001.HK", "name": "CK Hutchison Holdings"},
    {"ticker": "1038.HK", "name": "CK Infrastructure Holdings"},
    {"ticker": "0002.HK", "name": "CLP Holdings"},
    {"ticker": "0883.HK", "name": "CNOOC Limited"},
    {"ticker": "3750.HK", "name": "Contemporary Amperex Technology (CATL)"},
    {"ticker": "1093.HK", "name": "CSPC Pharmaceutical Group"},
    {"ticker": "2688.HK", "name": "ENN Energy Holdings"},
    {"ticker": "0027.HK", "name": "Galaxy Entertainment Group"},
    {"ticker": "0175.HK", "name": "Geely Automobile Holdings"},
    {"ticker": "6862.HK", "name": "Haidilao International Holding"},
    {"ticker": "6690.HK", "name": "Haier Smart Home"},
    {"ticker": "0101.HK", "name": "Hang Lung Properties"},
    {"ticker": "3692.HK", "name": "Hansoh Pharmaceutical Group"},
    {"ticker": "0012.HK", "name": "Henderson Land Development"},
    {"ticker": "1044.HK", "name": "Hengan International Group"},
    {"ticker": "0003.HK", "name": "Hong Kong and China Gas Company (Towngas)"},
    {"ticker": "0388.HK", "name": "Hong Kong Exchanges and Clearing"},
    {"ticker": "1347.HK", "name": "Hua Hong Semiconductor"},
    {"ticker": "1398.HK", "name": "Industrial and Commercial Bank of China (ICBC)"},
    {"ticker": "1801.HK", "name": "Innovent Biologics"},
    {"ticker": "1519.HK", "name": "J&T Global Express"},
    {"ticker": "6618.HK", "name": "JD Health International"},
    {"ticker": "2618.HK", "name": "JD Logistics"},
    {"ticker": "9618.HK", "name": "JD.com"},
    {"ticker": "1024.HK", "name": "Kuaishou Technology"},
    {"ticker": "6181.HK", "name": "Laopu Gold"},
    {"ticker": "0992.HK", "name": "Lenovo Group"},
    {"ticker": "2015.HK", "name": "Li Auto"},
    {"ticker": "2331.HK", "name": "Li Ning Company"},
    {"ticker": "0823.HK", "name": "Link Real Estate Investment Trust"},
    {"ticker": "0960.HK", "name": "Longfor Group Holdings"},
    {"ticker": "3690.HK", "name": "Meituan"},
    {"ticker": "0300.HK", "name": "Midea Group"},
    {"ticker": "0066.HK", "name": "MTR Corporation"},
    {"ticker": "9999.HK", "name": "NetEase"},
    {"ticker": "9901.HK", "name": "New Oriental Education & Technology Group"},
    {"ticker": "9633.HK", "name": "Nongfu Spring"},
    {"ticker": "0316.HK", "name": "Orient Overseas (International)"},
    {"ticker": "0857.HK", "name": "PetroChina Company"},
    {"ticker": "2318.HK", "name": "Ping An Insurance (Group) Company of China"},
    {"ticker": "9992.HK", "name": "Pop Mart International Group"},
    {"ticker": "0006.HK", "name": "Power Assets Holdings"},
    {"ticker": "1928.HK", "name": "Sands China"},
    {"ticker": "0981.HK", "name": "Semiconductor Manufacturing International Corporation (SMIC)"},
    {"ticker": "2313.HK", "name": "Shenzhou International Group Holdings"},
    {"ticker": "1177.HK", "name": "Sino Biopharmaceutical"},
    {"ticker": "0386.HK", "name": "Sinopec Corp (China Petroleum & Chemical)"},
    {"ticker": "1099.HK", "name": "Sinopharm Group"},
    {"ticker": "0016.HK", "name": "Sun Hung Kai Properties"},
    {"ticker": "2382.HK", "name": "Sunny Optical Technology (Group)"},
    {"ticker": "0669.HK", "name": "Techtronic Industries"},
    {"ticker": "0700.HK", "name": "Tencent Holdings"},
    {"ticker": "0322.HK", "name": "Tingyi (Cayman Islands) Holding"},
    {"ticker": "9961.HK", "name": "Trip.com Group"},
    {"ticker": "2338.HK", "name": "Weichai Power"},
    {"ticker": "0288.HK", "name": "WH Group"},
    {"ticker": "1997.HK", "name": "Wharf Real Estate Investment Company"},
    {"ticker": "2359.HK", "name": "WuXi AppTec"},
    {"ticker": "2269.HK", "name": "WuXi Biologics (Cayman)"},
    {"ticker": "1810.HK", "name": "Xiaomi Corporation"},
    {"ticker": "0868.HK", "name": "Xinyi Glass Holdings"},
    {"ticker": "0968.HK", "name": "Xinyi Solar Holdings"},
    {"ticker": "2899.HK", "name": "Zijin Mining Group"},
    {"ticker": "2057.HK", "name": "ZTO Express (Cayman)"},
]

# Chaque entreprise de COMPANIES porte son propre indice ("index" ajouté
# ici, pas dans CAC40_COMPANIES/DAX_COMPANIES/NASDAQ_COMPANIES/
# DOW_COMPANIES eux-mêmes, pour garder ces listes lisibles) — remplace
# l'ancienne constante unique INDEX_KEY, insuffisante dès qu'un 2e indice
# existe. INDEX_NAMES : nom affiché par indice, complété au fil de
# l'ajout de nouveaux indices.
#
# Sont exclues de FINANCIAL_SECTOR_TICKERS (méthodologie standard,
# EBITDA/EBIT disponibles) — sauf Goldman Sachs et JPMorgan Chase,
# établissements financiers, voir FINANCIAL_SECTOR_TICKERS plus bas.
# Euro Stoxx 50 : composantes du PDF officiel STOXX (SX5GT, dernière revue
# périodique). Tickers vérifiés (cours récents) depuis le VPS le 2026-10-04.
# CRH et Flutter ne sont cotées qu'en dollars (NYSE) : leur cours est en USD,
# la conversion en EUR reste à faire avant l'ajout au site (voir la branche).
EUROSTOXX50_COMPANIES = [
    {"ticker": "ASML.AS", "name": "ASML"},
    {"ticker": "MC.PA", "name": "LVMH"},
    {"ticker": "TTE.PA", "name": "TotalEnergies"},
    {"ticker": "SAP.DE", "name": "SAP"},
    {"ticker": "SIE.DE", "name": "Siemens"},
    {"ticker": "SAN.PA", "name": "Sanofi"},
    {"ticker": "OR.PA", "name": "L'Oréal"},
    {"ticker": "SU.PA", "name": "Schneider Electric"},
    {"ticker": "AI.PA", "name": "Air Liquide"},
    {"ticker": "ALV.DE", "name": "Allianz"},
    {"ticker": "AIR.PA", "name": "Airbus"},
    {"ticker": "RMS.PA", "name": "Hermès International"},
    {"ticker": "IBE.MC", "name": "Iberdrola"},
    {"ticker": "DTE.DE", "name": "Deutsche Telekom"},
    {"ticker": "DG.PA", "name": "Vinci"},
    {"ticker": "BNP.PA", "name": "BNP Paribas"},
    {"ticker": "MBG.DE", "name": "Mercedes-Benz Group"},
    {"ticker": "SAN.MC", "name": "Banco Santander"},
    {"ticker": "SAF.PA", "name": "Safran"},
    {"ticker": "EL.PA", "name": "EssilorLuxottica"},
    {"ticker": "CS.PA", "name": "AXA"},
    {"ticker": "BAYN.DE", "name": "Bayer"},
    {"ticker": "IFX.DE", "name": "Infineon Technologies"},
    {"ticker": "PRX.AS", "name": "Prosus"},
    {"ticker": "ABI.BR", "name": "Anheuser-Busch InBev"},
    {"ticker": "ENEL.MI", "name": "Enel"},
    {"ticker": "MUV2.DE", "name": "Münchener Rückversicherung"},
    {"ticker": "INGA.AS", "name": "ING Groep"},
    {"ticker": "ADYEN.AS", "name": "Adyen"},
    {"ticker": "DHL.DE", "name": "Deutsche Post"},
    {"ticker": "BBVA.MC", "name": "Banco Bilbao Vizcaya Argentaria"},
    {"ticker": "BAS.DE", "name": "BASF"},
    {"ticker": "RI.PA", "name": "Pernod Ricard"},
    {"ticker": "ISP.MI", "name": "Intesa Sanpaolo"},
    {"ticker": "ITX.MC", "name": "Industria de Diseño Textil"},
    {"ticker": "KER.PA", "name": "Kering"},
    {"ticker": "UCG.MI", "name": "UniCredit"},
    {"ticker": "STLAM.MI", "name": "Stellantis"},
    {"ticker": "CRH", "name": "CRH"},
    {"ticker": "NDA-FI.HE", "name": "Nordea Bank"},
    {"ticker": "BMW.DE", "name": "BMW"},
    {"ticker": "BN.PA", "name": "Danone"},
    {"ticker": "FLUT", "name": "Flutter Entertainment"},
    {"ticker": "DB1.DE", "name": "Deutsche Börse"},
    {"ticker": "ENI.MI", "name": "Eni"},
    {"ticker": "AD.AS", "name": "Ahold Delhaize"},
    {"ticker": "ADS.DE", "name": "Adidas"},
    {"ticker": "VOW3.DE", "name": "Volkswagen (actions privilégiées)"},
    {"ticker": "NOKIA.HE", "name": "Nokia"},
    {"ticker": "VNA.DE", "name": "Vonovia"},
]

# SBF 120 : composition officielle Euronext (capture du 2026-10-04, live.euronext.com). Tickers vérifiés depuis le VPS.
SBF120_COMPANIES = [
    {"ticker": "ABVX.PA", "name": "Abivax"},
    {"ticker": "AC.PA", "name": "Accor"},
    {"ticker": "ADP.PA", "name": "Aéroports de Paris"},
    {"ticker": "AF.PA", "name": "Air France-KLM"},
    {"ticker": "AI.PA", "name": "Air Liquide"},
    {"ticker": "AIR.PA", "name": "Airbus"},
    {"ticker": "ALO.PA", "name": "Alstom"},
    {"ticker": "ATE.PA", "name": "Alten"},
    {"ticker": "AMUN.PA", "name": "Amundi"},
    {"ticker": "APAM.AS", "name": "Aperam"},
    {"ticker": "MT.AS", "name": "ArcelorMittal"},
    {"ticker": "ARG.PA", "name": "Argan"},
    {"ticker": "AKE.PA", "name": "Arkema"},
    {"ticker": "ATO.PA", "name": "Atos"},
    {"ticker": "CS.PA", "name": "AXA"},
    {"ticker": "AYV.PA", "name": "Ayvens"},
    {"ticker": "BB.PA", "name": "BIC"},
    {"ticker": "BIM.PA", "name": "bioMérieux"},
    {"ticker": "BNP.PA", "name": "BNP Paribas"},
    {"ticker": "BOL.PA", "name": "Bolloré"},
    {"ticker": "EN.PA", "name": "Bouygues"},
    {"ticker": "BVI.PA", "name": "Bureau Veritas"},
    {"ticker": "CAP.PA", "name": "Capgemini"},
    {"ticker": "CARM.PA", "name": "Carmila"},
    {"ticker": "CA.PA", "name": "Carrefour"},
    {"ticker": "CLARI.PA", "name": "Clariane"},
    {"ticker": "COFA.PA", "name": "Coface"},
    {"ticker": "COV.PA", "name": "Covivio"},
    {"ticker": "ACA.PA", "name": "Crédit Agricole"},
    {"ticker": "BN.PA", "name": "Danone"},
    {"ticker": "AM.PA", "name": "Dassault Aviation"},
    {"ticker": "DSY.PA", "name": "Dassault Systèmes"},
    {"ticker": "DBV.PA", "name": "DBV Technologies"},
    {"ticker": "DBG.PA", "name": "Derichebourg"},
    {"ticker": "EDEN.PA", "name": "Edenred"},
    {"ticker": "FGR.PA", "name": "Eiffage"},
    {"ticker": "ELIS.PA", "name": "Elis"},
    {"ticker": "EMEIS.PA", "name": "Emeis"},
    {"ticker": "ENGI.PA", "name": "Engie"},
    {"ticker": "ERA.PA", "name": "Eramet"},
    {"ticker": "EL.PA", "name": "EssilorLuxottica"},
    {"ticker": "RF.PA", "name": "Eurazeo"},
    {"ticker": "ERF.PA", "name": "Eurofins Scientific"},
    {"ticker": "ENX.PA", "name": "Euronext"},
    {"ticker": "ETL.PA", "name": "Eutelsat"},
    {"ticker": "EXA.PA", "name": "Exail Technologies"},
    {"ticker": "EXENS.PA", "name": "Exosens"},
    {"ticker": "FDJU.PA", "name": "FDJ United"},
    {"ticker": "FRVIA.PA", "name": "Forvia"},
    {"ticker": "GFC.PA", "name": "Gecina"},
    {"ticker": "GNFT.PA", "name": "Genfit"},
    {"ticker": "GET.PA", "name": "Getlink"},
    {"ticker": "GTT.PA", "name": "GTT"},
    {"ticker": "RMS.PA", "name": "Hermès International"},
    {"ticker": "ICAD.PA", "name": "Icade"},
    {"ticker": "IDL.PA", "name": "ID Logistics"},
    {"ticker": "NK.PA", "name": "Imerys"},
    {"ticker": "IVA.PA", "name": "Inventiva"},
    {"ticker": "IPN.PA", "name": "Ipsen"},
    {"ticker": "IPS.PA", "name": "Ipsos"},
    {"ticker": "DEC.PA", "name": "JCDecaux"},
    {"ticker": "KER.PA", "name": "Kering"},
    {"ticker": "LI.PA", "name": "Klépierre"},
    {"ticker": "OR.PA", "name": "L'Oréal"},
    {"ticker": "LR.PA", "name": "Legrand"},
    {"ticker": "FII.PA", "name": "LISI"},
    {"ticker": "MC.PA", "name": "LVMH"},
    {"ticker": "MAU.PA", "name": "Maurel & Prom"},
    {"ticker": "MEDCL.PA", "name": "Medincell"},
    {"ticker": "MERY.PA", "name": "Mercialys"},
    {"ticker": "MRN.PA", "name": "Mersen"},
    {"ticker": "MMT.PA", "name": "M6 Métropole Télévision"},
    {"ticker": "ML.PA", "name": "Michelin"},
    {"ticker": "NANO.PA", "name": "Nanobiotix"},
    {"ticker": "NEX.PA", "name": "Nexans"},
    {"ticker": "OPM.PA", "name": "OPmobility"},
    {"ticker": "ORA.PA", "name": "Orange"},
    {"ticker": "RI.PA", "name": "Pernod Ricard"},
    {"ticker": "PLX.PA", "name": "Pluxee"},
    {"ticker": "PUB.PA", "name": "Publicis Groupe"},
    {"ticker": "RCO.PA", "name": "Rémy Cointreau"},
    {"ticker": "RNO.PA", "name": "Renault"},
    {"ticker": "RXL.PA", "name": "Rexel"},
    {"ticker": "RUI.PA", "name": "Rubis"},
    {"ticker": "SK.PA", "name": "SEB"},
    {"ticker": "SAF.PA", "name": "Safran"},
    {"ticker": "SGO.PA", "name": "Saint-Gobain"},
    {"ticker": "SAN.PA", "name": "Sanofi"},
    {"ticker": "DIM.PA", "name": "Sartorius Stedim Biotech"},
    {"ticker": "SU.PA", "name": "Schneider Electric"},
    {"ticker": "SCR.PA", "name": "SCOR"},
    {"ticker": "SESG.PA", "name": "SES"},
    {"ticker": "GLE.PA", "name": "Société Générale"},
    {"ticker": "SW.PA", "name": "Sodexo"},
    {"ticker": "SOI.PA", "name": "Soitec"},
    {"ticker": "SOLB.BR", "name": "Solvay"},
    {"ticker": "SOP.PA", "name": "Sopra Steria"},
    {"ticker": "SPIE.PA", "name": "SPIE"},
    {"ticker": "STLAP.PA", "name": "Stellantis"},
    {"ticker": "STMPA.PA", "name": "STMicroelectronics"},
    {"ticker": "TE.PA", "name": "Technip Energies"},
    {"ticker": "TEP.PA", "name": "Teleperformance"},
    {"ticker": "TFI.PA", "name": "TF1"},
    {"ticker": "HO.PA", "name": "Thales"},
    {"ticker": "TTE.PA", "name": "TotalEnergies"},
    {"ticker": "TRI.PA", "name": "Trigano"},
    {"ticker": "UBI.PA", "name": "Ubisoft"},
    {"ticker": "URW.PA", "name": "Unibail-Rodamco-Westfield"},
    {"ticker": "FR.PA", "name": "Valeo"},
    {"ticker": "VK.PA", "name": "Vallourec"},
    {"ticker": "VLA.PA", "name": "Valneva"},
    {"ticker": "VIE.PA", "name": "Veolia"},
    {"ticker": "VCT.PA", "name": "Vicat"},
    {"ticker": "DG.PA", "name": "Vinci"},
    {"ticker": "VIRP.PA", "name": "Virbac"},
    {"ticker": "VIRI.PA", "name": "Viridien"},
    {"ticker": "VIV.PA", "name": "Vivendi"},
    {"ticker": "VU.PA", "name": "Vusion"},
    {"ticker": "MF.PA", "name": "Wendel"},
    {"ticker": "WLN.PA", "name": "Worldline"},
]

# AEX All-Share : composition officielle Euronext (capture du 2026-10-04, live.euronext.com). 115 valeurs ; BM3EAC et GIG Group exclues (aucune donnée Yahoo).
AEXALL_COMPANIES = [
    {"ticker": "AALB.AS", "name": "AALBERTS NV"},
    {"ticker": "ABN.AS", "name": "ABN AMRO BANK N.V."},
    {"ticker": "AXS.AS", "name": "ACCSYS"},
    {"ticker": "ACOMO.AS", "name": "ACOMO"},
    {"ticker": "ADYEN.AS", "name": "ADYEN"},
    {"ticker": "AED.BR", "name": "AEDIFICA"},
    {"ticker": "AGN.AS", "name": "AEGON"},
    {"ticker": "AGIL.AS", "name": "Agility Capital H"},
    {"ticker": "AD.AS", "name": "AHOLD DELHAIZE"},
    {"ticker": "AF.PA", "name": "AIR FRANCE-KLM"},
    {"ticker": "AJAX.AS", "name": "AJAX"},
    {"ticker": "AKZA.AS", "name": "AKZO NOBEL"},
    {"ticker": "ALFEN.AS", "name": "ALFEN"},
    {"ticker": "ALLFG.AS", "name": "ALLFUNDS GROUP"},
    {"ticker": "AMUND.AS", "name": "ALMUNDA PRO NV"},
    {"ticker": "ALX.AS", "name": "ALUMEXX N.V."},
    {"ticker": "AMG.AS", "name": "AMG"},
    {"ticker": "APAM.AS", "name": "APERAM"},
    {"ticker": "ARCAD.AS", "name": "ARCADIS"},
    {"ticker": "MT.AS", "name": "ARCELORMITTAL SA"},
    {"ticker": "ASM.AS", "name": "ASM INTERNATIONAL"},
    {"ticker": "ASML.AS", "name": "ASML HOLDING"},
    {"ticker": "ASRNL.AS", "name": "ASR NEDERLAND"},
    {"ticker": "AVTX.AS", "name": "AVANTIUM"},
    {"ticker": "AZRN.AS", "name": "AZERION"},
    {"ticker": "BAMNB.AS", "name": "BAM GROEP KON"},
    {"ticker": "BNJ.AS", "name": "BANIJAY GROUP"},
    {"ticker": "BFIT.AS", "name": "BASIC-FIT"},
    {"ticker": "BESI.AS", "name": "BE SEMICONDUCTOR"},
    {"ticker": "BEVER.AS", "name": "BEVER HOLDING"},
    {"ticker": "BRNL.AS", "name": "BRUNEL INTERNAT"},
    {"ticker": "CABKA.AS", "name": "CABKA"},
    {"ticker": "CMCOM.AS", "name": "CM.COM"},
    {"ticker": "CRBN.AS", "name": "CORBION"},
    {"ticker": "CSG.AS", "name": "CSG"},
    {"ticker": "CTAC.AS", "name": "CTAC"},
    {"ticker": "CTPNV.AS", "name": "CTP"},
    {"ticker": "CVC.AS", "name": "CVC CAPITAL"},
    {"ticker": "DSFIR.AS", "name": "DSM FIRMENICH AG"},
    {"ticker": "EAS2P.AS", "name": "EASE2PAY NV"},
    {"ticker": "EBUS.AS", "name": "EBUSCO HOLDING"},
    {"ticker": "ENVI.AS", "name": "ENVIPCO HOLDING"},
    {"ticker": "ERC.AS", "name": "ER Capital"},
    {"ticker": "ECT.AS", "name": "EUROCASTLE INVEST."},
    {"ticker": "ECMPA.AS", "name": "EUROCOMMERCIAL"},
    {"ticker": "ENX.PA", "name": "EURONEXT"},
    {"ticker": "EXO.AS", "name": "EXOR NV"},
    {"ticker": "FAGR.BR", "name": "FAGRON"},
    {"ticker": "FAST.AS", "name": "FASTNED"},
    {"ticker": "RACE.MI", "name": "FERRARI GROUP"},
    {"ticker": "FLOW.AS", "name": "FLOW TRADERS"},
    {"ticker": "FFARM.AS", "name": "FORFARMERS"},
    {"ticker": "FUR.AS", "name": "FUGRO"},
    {"ticker": "EARTH.AS", "name": "GREEN EARTH GROUP"},
    {"ticker": "HAL.AS", "name": "HAL TRUST"},
    {"ticker": "HAVAS.AS", "name": "HAVAS"},
    {"ticker": "HWK.AS", "name": "HAWICK DATA NV"},
    {"ticker": "HEIJM.AS", "name": "HEIJMANS KON"},
    {"ticker": "HEIA.AS", "name": "HEINEKEN"},
    {"ticker": "HEIO.AS", "name": "HEINEKEN HOLDING"},
    {"ticker": "HOLCO.AS", "name": "HOLLAND COLOURS"},
    {"ticker": "HYDRA.AS", "name": "HYDRATEC"},
    {"ticker": "IMCD.AS", "name": "IMCD"},
    {"ticker": "INGA.AS", "name": "ING GROEP N.V."},
    {"ticker": "INPST.AS", "name": "INPOST"},
    {"ticker": "KENDR.AS", "name": "KENDRION"},
    {"ticker": "KPN.AS", "name": "KPN KON"},
    {"ticker": "LKFT.AS", "name": "LAKEFRONT BIOTHER."},
    {"ticker": "LVIDE.AS", "name": "LAVIDE HOLDING"},
    {"ticker": "MICC.AS", "name": "MAGNUM"},
    {"ticker": "NEDSE.AS", "name": "MKB Nedsense"},
    {"ticker": "MORE.AS", "name": "MOREFIELD GROUP"},
    {"ticker": "MTRK.AS", "name": "MOTORK"},
    {"ticker": "NAI.AS", "name": "NAI ORD SHARES"},
    {"ticker": "NEDAP.AS", "name": "NEDAP"},
    {"ticker": "NRP.AS", "name": "NEPI ROCKCASTLE"},
    {"ticker": "NSE.AS", "name": "NEW SOURCES ENERGY"},
    {"ticker": "NN.AS", "name": "NN GROUP"},
    {"ticker": "NSI.AS", "name": "NSI N.V."},
    {"ticker": "NXFIL.AS", "name": "NX FILTRATION"},
    {"ticker": "OCI.AS", "name": "OCI"},
    {"ticker": "ONWD.BR", "name": "ONWARD MEDICAL"},
    {"ticker": "PBH.AS", "name": "PB HOLDING"},
    {"ticker": "PHARM.AS", "name": "PHARMING GROUP"},
    {"ticker": "PHIA.AS", "name": "PHILIPS KON"},
    {"ticker": "PORF.AS", "name": "PORCELEYNE FLES"},
    {"ticker": "PNL.AS", "name": "POSTNL"},
    {"ticker": "PRX.AS", "name": "PROSUS"},
    {"ticker": "QEV.AS", "name": "QEV"},
    {"ticker": "RAND.AS", "name": "RANDSTAD NV"},
    {"ticker": "REN.AS", "name": "RELX"},
    {"ticker": "RET.BR", "name": "RETAIL ESTATES"},
    {"ticker": "SGO.PA", "name": "SAINT GOBAIN"},
    {"ticker": "SBMO.AS", "name": "SBM OFFSHORE"},
    {"ticker": "SHELL.AS", "name": "SHELL PLC"},
    {"ticker": "SIFG.AS", "name": "SIF HOLDING"},
    {"ticker": "LIGHT.AS", "name": "SIGNIFY NV"},
    {"ticker": "SLIGR.AS", "name": "SLIGRO FOOD GROUP"},
    {"ticker": "SWICH.AS", "name": "SWI CAPITAL"},
    {"ticker": "TFG.AS", "name": "TETRAGON FIN GRP"},
    {"ticker": "THEON.AS", "name": "THEON INTERNAT"},
    {"ticker": "TWEKA.AS", "name": "TKH GROUP"},
    {"ticker": "TOM2.AS", "name": "TOMTOM"},
    {"ticker": "TRIO.AS", "name": "TRIODOS BANK"},
    {"ticker": "UMG.AS", "name": "UMG"},
    {"ticker": "UNA.AS", "name": "UNILEVER"},
    {"ticker": "VLK.AS", "name": "V LANSCHOT KEMPEN"},
    {"ticker": "VALUE.AS", "name": "VALUE8"},
    {"ticker": "VASTB.BR", "name": "VASTNED"},
    {"ticker": "VVY.AS", "name": "VIVORYON"},
    {"ticker": "VTA.AS", "name": "VOLTA FINANCE"},
    {"ticker": "VPK.AS", "name": "VOPAK"},
    {"ticker": "WDP.BR", "name": "WDP"},
    {"ticker": "WHA.AS", "name": "WERELDHAVE"},
    {"ticker": "WKL.AS", "name": "WOLTERS KLUWER"},
]

# S&P 500 : composition (table Wikipedia, capture du 2026-10-05). Source secondaire :
# le site officiel S&P DJI n'est pas lisible ici. Tickers vérifiés sur Yahoo
# (classes multiples avec un tiret, ex. BRK-B). Les valeurs déjà présentes dans
# un autre indice gardent leur indice d'origine (also_indices).
SP500_COMPANIES = [
    {"ticker": "MMM", "name": "3M"},
    {"ticker": "AOS", "name": "A. O. Smith"},
    {"ticker": "ABT", "name": "Abbott Laboratories"},
    {"ticker": "ABBV", "name": "AbbVie"},
    {"ticker": "ACN", "name": "Accenture"},
    {"ticker": "ADBE", "name": "Adobe Inc."},
    {"ticker": "AMD", "name": "Advanced Micro Devices"},
    {"ticker": "AES", "name": "AES Corporation"},
    {"ticker": "AFL", "name": "Aflac"},
    {"ticker": "A", "name": "Agilent Technologies"},
    {"ticker": "APD", "name": "Air Products"},
    {"ticker": "ABNB", "name": "Airbnb"},
    {"ticker": "AKAM", "name": "Akamai Technologies"},
    {"ticker": "ALB", "name": "Albemarle Corporation"},
    {"ticker": "ARE", "name": "Alexandria Real Estate Equities"},
    {"ticker": "ALGN", "name": "Align Technology"},
    {"ticker": "ALLE", "name": "Allegion"},
    {"ticker": "LNT", "name": "Alliant Energy"},
    {"ticker": "ALL", "name": "Allstate"},
    {"ticker": "GOOGL", "name": "Alphabet Inc. (Class A)"},
    {"ticker": "GOOG", "name": "Alphabet Inc. (Class C)"},
    {"ticker": "MO", "name": "Altria"},
    {"ticker": "AMZN", "name": "Amazon"},
    {"ticker": "AMCR", "name": "Amcor"},
    {"ticker": "AEE", "name": "Ameren"},
    {"ticker": "AEP", "name": "American Electric Power"},
    {"ticker": "AXP", "name": "American Express"},
    {"ticker": "AIG", "name": "American International Group"},
    {"ticker": "AMT", "name": "American Tower"},
    {"ticker": "AWK", "name": "American Water Works"},
    {"ticker": "AMP", "name": "Ameriprise Financial"},
    {"ticker": "AME", "name": "Ametek"},
    {"ticker": "AMGN", "name": "Amgen"},
    {"ticker": "APH", "name": "Amphenol"},
    {"ticker": "ADI", "name": "Analog Devices"},
    {"ticker": "AON", "name": "Aon plc"},
    {"ticker": "APA", "name": "APA Corporation"},
    {"ticker": "APO", "name": "Apollo Global Management"},
    {"ticker": "AAPL", "name": "Apple Inc."},
    {"ticker": "AMAT", "name": "Applied Materials"},
    {"ticker": "APP", "name": "AppLovin"},
    {"ticker": "APTV", "name": "Aptiv"},
    {"ticker": "ACGL", "name": "Arch Capital Group"},
    {"ticker": "ADM", "name": "Archer Daniels Midland"},
    {"ticker": "ARES", "name": "Ares Management"},
    {"ticker": "ANET", "name": "Arista Networks"},
    {"ticker": "AJG", "name": "Arthur J. Gallagher & Co."},
    {"ticker": "AIZ", "name": "Assurant"},
    {"ticker": "T", "name": "AT&T"},
    {"ticker": "ATO", "name": "Atmos Energy"},
    {"ticker": "ADSK", "name": "Autodesk"},
    {"ticker": "ADP", "name": "Automatic Data Processing"},
    {"ticker": "AZO", "name": "AutoZone"},
    {"ticker": "AVY", "name": "Avery Dennison"},
    {"ticker": "AXON", "name": "Axon Enterprise"},
    {"ticker": "BKR", "name": "Baker Hughes"},
    {"ticker": "BALL", "name": "Ball Corporation"},
    {"ticker": "BAC", "name": "Bank of America"},
    {"ticker": "BAX", "name": "Baxter International"},
    {"ticker": "BDX", "name": "Becton Dickinson"},
    {"ticker": "BRK-B", "name": "Berkshire Hathaway"},
    {"ticker": "BBY", "name": "Best Buy"},
    {"ticker": "TECH", "name": "Bio-Techne"},
    {"ticker": "BIIB", "name": "Biogen"},
    {"ticker": "BLK", "name": "BlackRock"},
    {"ticker": "BX", "name": "Blackstone Inc."},
    {"ticker": "XYZ", "name": "Block, Inc."},
    {"ticker": "BE", "name": "Bloom Energy"},
    {"ticker": "BNY", "name": "BNY Mellon"},
    {"ticker": "BA", "name": "Boeing"},
    {"ticker": "BKNG", "name": "Booking Holdings"},
    {"ticker": "BSX", "name": "Boston Scientific"},
    {"ticker": "BMY", "name": "Bristol Myers Squibb"},
    {"ticker": "AVGO", "name": "Broadcom"},
    {"ticker": "BR", "name": "Broadridge Financial Solutions"},
    {"ticker": "BRO", "name": "Brown & Brown"},
    {"ticker": "BF-B", "name": "Brown–Forman"},
    {"ticker": "BG", "name": "Bunge Global"},
    {"ticker": "BXP", "name": "BXP, Inc."},
    {"ticker": "CHRW", "name": "C.H. Robinson"},
    {"ticker": "CDNS", "name": "Cadence Design Systems"},
    {"ticker": "CPT", "name": "Camden Property Trust"},
    {"ticker": "COF", "name": "Capital One"},
    {"ticker": "CAH", "name": "Cardinal Health"},
    {"ticker": "CCL", "name": "Carnival Corporation"},
    {"ticker": "CARR", "name": "Carrier Global"},
    {"ticker": "CVNA", "name": "Carvana"},
    {"ticker": "CASY", "name": "Casey's"},
    {"ticker": "CAT", "name": "Caterpillar Inc."},
    {"ticker": "CBOE", "name": "Cboe Global Markets"},
    {"ticker": "CBRE", "name": "CBRE Group"},
    {"ticker": "CDW", "name": "CDW Corporation"},
    {"ticker": "COR", "name": "Cencora"},
    {"ticker": "CNC", "name": "Centene Corporation"},
    {"ticker": "CNP", "name": "CenterPoint Energy"},
    {"ticker": "CF", "name": "CF Industries"},
    {"ticker": "CRL", "name": "Charles River Laboratories"},
    {"ticker": "SCHW", "name": "Charles Schwab Corporation"},
    {"ticker": "CHTR", "name": "Charter Communications"},
    {"ticker": "CVX", "name": "Chevron Corporation"},
    {"ticker": "CMG", "name": "Chipotle Mexican Grill"},
    {"ticker": "CB", "name": "Chubb Limited"},
    {"ticker": "CHD", "name": "Church & Dwight"},
    {"ticker": "CIEN", "name": "Ciena"},
    {"ticker": "CI", "name": "Cigna"},
    {"ticker": "CINF", "name": "Cincinnati Financial"},
    {"ticker": "CTAS", "name": "Cintas"},
    {"ticker": "CSCO", "name": "Cisco"},
    {"ticker": "C", "name": "Citigroup"},
    {"ticker": "CFG", "name": "Citizens Financial Group"},
    {"ticker": "CLX", "name": "Clorox"},
    {"ticker": "CME", "name": "CME Group"},
    {"ticker": "CMS", "name": "CMS Energy"},
    {"ticker": "KO", "name": "Coca-Cola Company (The)"},
    {"ticker": "CTSH", "name": "Cognizant"},
    {"ticker": "COHR", "name": "Coherent Corp."},
    {"ticker": "COIN", "name": "Coinbase"},
    {"ticker": "CL", "name": "Colgate-Palmolive"},
    {"ticker": "CMCSA", "name": "Comcast"},
    {"ticker": "FIX", "name": "Comfort Systems USA"},
    {"ticker": "COP", "name": "ConocoPhillips"},
    {"ticker": "ED", "name": "Consolidated Edison"},
    {"ticker": "STZ", "name": "Constellation Brands"},
    {"ticker": "CEG", "name": "Constellation Energy"},
    {"ticker": "COO", "name": "Cooper Companies (The)"},
    {"ticker": "CPRT", "name": "Copart"},
    {"ticker": "GLW", "name": "Corning Inc."},
    {"ticker": "CPAY", "name": "Corpay"},
    {"ticker": "CTVA", "name": "Corteva"},
    {"ticker": "CSGP", "name": "CoStar Group"},
    {"ticker": "COST", "name": "Costco"},
    {"ticker": "CRH", "name": "CRH plc"},
    {"ticker": "CRWD", "name": "CrowdStrike"},
    {"ticker": "CCI", "name": "Crown Castle"},
    {"ticker": "CSX", "name": "CSX Corporation"},
    {"ticker": "CMI", "name": "Cummins"},
    {"ticker": "CVS", "name": "CVS Health"},
    {"ticker": "DHR", "name": "Danaher Corporation"},
    {"ticker": "DRI", "name": "Darden Restaurants"},
    {"ticker": "DDOG", "name": "Datadog"},
    {"ticker": "DVA", "name": "DaVita"},
    {"ticker": "DECK", "name": "Deckers Brands"},
    {"ticker": "DE", "name": "Deere & Company"},
    {"ticker": "DELL", "name": "Dell Technologies"},
    {"ticker": "DAL", "name": "Delta Air Lines"},
    {"ticker": "DVN", "name": "Devon Energy"},
    {"ticker": "DXCM", "name": "Dexcom"},
    {"ticker": "FANG", "name": "Diamondback Energy"},
    {"ticker": "DLR", "name": "Digital Realty"},
    {"ticker": "DG", "name": "Dollar General"},
    {"ticker": "DLTR", "name": "Dollar Tree"},
    {"ticker": "D", "name": "Dominion Energy"},
    {"ticker": "DPZ", "name": "Domino's"},
    {"ticker": "DASH", "name": "DoorDash"},
    {"ticker": "DOV", "name": "Dover Corporation"},
    {"ticker": "DOW", "name": "Dow Inc."},
    {"ticker": "DHI", "name": "D. R. Horton"},
    {"ticker": "DTE", "name": "DTE Energy"},
    {"ticker": "DUK", "name": "Duke Energy"},
    {"ticker": "DD", "name": "DuPont"},
    {"ticker": "ETN", "name": "Eaton Corporation"},
    {"ticker": "EBAY", "name": "eBay Inc."},
    {"ticker": "ECHO", "name": "EchoStar"},
    {"ticker": "ECL", "name": "Ecolab"},
    {"ticker": "EIX", "name": "Edison International"},
    {"ticker": "EW", "name": "Edwards Lifesciences"},
    {"ticker": "ELV", "name": "Elevance Health"},
    {"ticker": "EME", "name": "Emcor"},
    {"ticker": "EMR", "name": "Emerson Electric"},
    {"ticker": "ETR", "name": "Entergy"},
    {"ticker": "EOG", "name": "EOG Resources"},
    {"ticker": "EQT", "name": "EQT Corporation"},
    {"ticker": "EFX", "name": "Equifax"},
    {"ticker": "EQIX", "name": "Equinix"},
    {"ticker": "ERIE", "name": "Erie Indemnity"},
    {"ticker": "ESS", "name": "Essex Property Trust"},
    {"ticker": "EL", "name": "Estée Lauder Companies (The)"},
    {"ticker": "EG", "name": "Everest Group"},
    {"ticker": "EVRG", "name": "Evergy"},
    {"ticker": "P", "name": "Everpure"},
    {"ticker": "ES", "name": "Eversource Energy"},
    {"ticker": "EXC", "name": "Exelon"},
    {"ticker": "EXE", "name": "Expand Energy"},
    {"ticker": "EXPE", "name": "Expedia Group"},
    {"ticker": "EXPD", "name": "Expeditors International"},
    {"ticker": "EXR", "name": "Extra Space Storage"},
    {"ticker": "XOM", "name": "ExxonMobil"},
    {"ticker": "FFIV", "name": "F5, Inc."},
    {"ticker": "FDS", "name": "FactSet"},
    {"ticker": "FICO", "name": "Fair Isaac"},
    {"ticker": "FAST", "name": "Fastenal"},
    {"ticker": "FRT", "name": "Federal Realty Investment Trust"},
    {"ticker": "FDX", "name": "FedEx"},
    {"ticker": "FDXF", "name": "FedEx Freight"},
    {"ticker": "FERG", "name": "Ferguson Enterprises"},
    {"ticker": "FIS", "name": "Fidelity National Information Services"},
    {"ticker": "FITB", "name": "Fifth Third Bancorp"},
    {"ticker": "FSLR", "name": "First Solar"},
    {"ticker": "FE", "name": "FirstEnergy"},
    {"ticker": "FISV", "name": "Fiserv"},
    {"ticker": "FLEX", "name": "Flex Ltd."},
    {"ticker": "F", "name": "Ford Motor Company"},
    {"ticker": "FTNT", "name": "Fortinet"},
    {"ticker": "FTV", "name": "Fortive"},
    {"ticker": "FOXA", "name": "Fox Corporation (Class A)"},
    {"ticker": "FOX", "name": "Fox Corporation (Class B)"},
    {"ticker": "BEN", "name": "Franklin Resources"},
    {"ticker": "FCX", "name": "Freeport-McMoRan"},
    {"ticker": "GRMN", "name": "Garmin"},
    {"ticker": "IT", "name": "Gartner"},
    {"ticker": "GE", "name": "GE Aerospace"},
    {"ticker": "GEHC", "name": "GE HealthCare"},
    {"ticker": "GEV", "name": "GE Vernova"},
    {"ticker": "GEN", "name": "Gen Digital"},
    {"ticker": "GNRC", "name": "Generac"},
    {"ticker": "GD", "name": "General Dynamics"},
    {"ticker": "GIS", "name": "General Mills"},
    {"ticker": "GM", "name": "General Motors"},
    {"ticker": "GPC", "name": "Genuine Parts Company"},
    {"ticker": "GILD", "name": "Gilead Sciences"},
    {"ticker": "GPN", "name": "Global Payments"},
    {"ticker": "GL", "name": "Globe Life"},
    {"ticker": "GDDY", "name": "GoDaddy"},
    {"ticker": "GS", "name": "Goldman Sachs"},
    {"ticker": "HAL", "name": "Halliburton"},
    {"ticker": "HIG", "name": "Hartford (The)"},
    {"ticker": "HAS", "name": "Hasbro"},
    {"ticker": "HCA", "name": "HCA Healthcare"},
    {"ticker": "DOC", "name": "Healthpeak Properties"},
    {"ticker": "HSIC", "name": "Henry Schein"},
    {"ticker": "HSY", "name": "Hershey Company (The)"},
    {"ticker": "HPE", "name": "Hewlett Packard Enterprise"},
    {"ticker": "HLT", "name": "Hilton Worldwide"},
    {"ticker": "HD", "name": "Home Depot (The)"},
    {"ticker": "HONA", "name": "Honeywell Aerospace"},
    {"ticker": "HON", "name": "Honeywell Technologies"},
    {"ticker": "HRL", "name": "Hormel Foods"},
    {"ticker": "HST", "name": "Host Hotels & Resorts"},
    {"ticker": "HWM", "name": "Howmet Aerospace"},
    {"ticker": "HPQ", "name": "HP Inc."},
    {"ticker": "HUBB", "name": "Hubbell Incorporated"},
    {"ticker": "HUM", "name": "Humana"},
    {"ticker": "HBAN", "name": "Huntington Bancshares"},
    {"ticker": "HII", "name": "Huntington Ingalls Industries"},
    {"ticker": "IBM", "name": "IBM"},
    {"ticker": "IEX", "name": "IDEX Corporation"},
    {"ticker": "IDXX", "name": "Idexx Laboratories"},
    {"ticker": "ITW", "name": "Illinois Tool Works"},
    {"ticker": "ILMN", "name": "Illumina, Inc."},
    {"ticker": "INCY", "name": "Incyte"},
    {"ticker": "IR", "name": "Ingersoll Rand"},
    {"ticker": "PODD", "name": "Insulet Corporation"},
    {"ticker": "INTC", "name": "Intel"},
    {"ticker": "IBKR", "name": "Interactive Brokers"},
    {"ticker": "ICE", "name": "Intercontinental Exchange"},
    {"ticker": "IFF", "name": "International Flavors & Fragrances"},
    {"ticker": "IP", "name": "International Paper"},
    {"ticker": "INTU", "name": "Intuit"},
    {"ticker": "ISRG", "name": "Intuitive Surgical"},
    {"ticker": "IVZ", "name": "Invesco"},
    {"ticker": "INVH", "name": "Invitation Homes"},
    {"ticker": "IQV", "name": "IQVIA"},
    {"ticker": "IRM", "name": "Iron Mountain"},
    {"ticker": "JBHT", "name": "J.B. Hunt"},
    {"ticker": "JBL", "name": "Jabil"},
    {"ticker": "JKHY", "name": "Jack Henry & Associates"},
    {"ticker": "J", "name": "Jacobs Solutions"},
    {"ticker": "JNJ", "name": "Johnson & Johnson"},
    {"ticker": "JCI", "name": "Johnson Controls"},
    {"ticker": "JPM", "name": "JPMorgan Chase"},
    {"ticker": "KVUE", "name": "Kenvue"},
    {"ticker": "KDP", "name": "Keurig Dr Pepper"},
    {"ticker": "KEY", "name": "KeyCorp"},
    {"ticker": "KEYS", "name": "Keysight Technologies"},
    {"ticker": "KMB", "name": "Kimberly-Clark"},
    {"ticker": "KIM", "name": "Kimco Realty"},
    {"ticker": "KMI", "name": "Kinder Morgan"},
    {"ticker": "KKR", "name": "KKR & Co."},
    {"ticker": "KLAC", "name": "KLA Corporation"},
    {"ticker": "KHC", "name": "Kraft Heinz"},
    {"ticker": "KR", "name": "Kroger"},
    {"ticker": "LHX", "name": "L3Harris"},
    {"ticker": "LH", "name": "Labcorp"},
    {"ticker": "LRCX", "name": "Lam Research"},
    {"ticker": "LVS", "name": "Las Vegas Sands"},
    {"ticker": "LDOS", "name": "Leidos"},
    {"ticker": "LEN", "name": "Lennar"},
    {"ticker": "LII", "name": "Lennox International"},
    {"ticker": "LLY", "name": "Lilly (Eli)"},
    {"ticker": "LIN", "name": "Linde plc"},
    {"ticker": "LYV", "name": "Live Nation Entertainment"},
    {"ticker": "LMT", "name": "Lockheed Martin"},
    {"ticker": "L", "name": "Loews Corporation"},
    {"ticker": "LOW", "name": "Lowe's"},
    {"ticker": "LULU", "name": "Lululemon Athletica"},
    {"ticker": "LITE", "name": "Lumentum"},
    {"ticker": "LYB", "name": "LyondellBasell"},
    {"ticker": "MTB", "name": "M&T Bank"},
    {"ticker": "MPC", "name": "Marathon Petroleum"},
    {"ticker": "MAR", "name": "Marriott International"},
    {"ticker": "MRSH", "name": "Marsh McLennan"},
    {"ticker": "MLM", "name": "Martin Marietta Materials"},
    {"ticker": "MRVL", "name": "Marvell Technology"},
    {"ticker": "MAS", "name": "Masco"},
    {"ticker": "MA", "name": "Mastercard"},
    {"ticker": "MKC", "name": "McCormick & Company"},
    {"ticker": "MCD", "name": "McDonald's"},
    {"ticker": "MCK", "name": "McKesson Corporation"},
    {"ticker": "MDT", "name": "Medtronic"},
    {"ticker": "MRK", "name": "Merck & Co."},
    {"ticker": "META", "name": "Meta Platforms"},
    {"ticker": "MET", "name": "MetLife"},
    {"ticker": "MTD", "name": "Mettler Toledo"},
    {"ticker": "MGM", "name": "MGM Resorts"},
    {"ticker": "MCHP", "name": "Microchip Technology"},
    {"ticker": "MU", "name": "Micron Technology"},
    {"ticker": "MSFT", "name": "Microsoft"},
    {"ticker": "MAA", "name": "Mid-America Apartment Communities"},
    {"ticker": "MRNA", "name": "Moderna"},
    {"ticker": "MDLZ", "name": "Mondelez International"},
    {"ticker": "MPWR", "name": "Monolithic Power Systems"},
    {"ticker": "MNST", "name": "Monster Beverage"},
    {"ticker": "MCO", "name": "Moody's Corporation"},
    {"ticker": "MS", "name": "Morgan Stanley"},
    {"ticker": "MOS", "name": "Mosaic Company (The)"},
    {"ticker": "MSI", "name": "Motorola Solutions"},
    {"ticker": "MSCI", "name": "MSCI"},
    {"ticker": "NDAQ", "name": "Nasdaq, Inc."},
    {"ticker": "NTAP", "name": "NetApp"},
    {"ticker": "NFLX", "name": "Netflix"},
    {"ticker": "NEM", "name": "Newmont"},
    {"ticker": "NWSA", "name": "News Corp (Class A)"},
    {"ticker": "NWS", "name": "News Corp (Class B)"},
    {"ticker": "NEE", "name": "NextEra Energy"},
    {"ticker": "NKE", "name": "Nike, Inc."},
    {"ticker": "NI", "name": "NiSource"},
    {"ticker": "NDSN", "name": "Nordson Corporation"},
    {"ticker": "NSC", "name": "Norfolk Southern"},
    {"ticker": "NTRS", "name": "Northern Trust"},
    {"ticker": "NOC", "name": "Northrop Grumman"},
    {"ticker": "NCLH", "name": "Norwegian Cruise Line Holdings"},
    {"ticker": "NRG", "name": "NRG Energy"},
    {"ticker": "NUE", "name": "Nucor"},
    {"ticker": "NVDA", "name": "Nvidia"},
    {"ticker": "NVR", "name": "NVR, Inc."},
    {"ticker": "NXPI", "name": "NXP Semiconductors"},
    {"ticker": "ORLY", "name": "O'Reilly Automotive"},
    {"ticker": "OXY", "name": "Occidental Petroleum"},
    {"ticker": "ODFL", "name": "Old Dominion"},
    {"ticker": "OMC", "name": "Omnicom Group"},
    {"ticker": "ON", "name": "ON Semiconductor"},
    {"ticker": "OKE", "name": "Oneok"},
    {"ticker": "ORCL", "name": "Oracle Corporation"},
    {"ticker": "OTIS", "name": "Otis Worldwide"},
    {"ticker": "PCAR", "name": "Paccar"},
    {"ticker": "PKG", "name": "Packaging Corporation of America"},
    {"ticker": "PLTR", "name": "Palantir Technologies"},
    {"ticker": "PANW", "name": "Palo Alto Networks"},
    {"ticker": "PSKY", "name": "Paramount Skydance Corporation"},
    {"ticker": "PH", "name": "Parker Hannifin"},
    {"ticker": "PAYX", "name": "Paychex"},
    {"ticker": "PYPL", "name": "PayPal"},
    {"ticker": "PNR", "name": "Pentair"},
    {"ticker": "PEP", "name": "PepsiCo"},
    {"ticker": "PFE", "name": "Pfizer"},
    {"ticker": "PCG", "name": "PG&E Corporation"},
    {"ticker": "PM", "name": "Philip Morris International"},
    {"ticker": "PSX", "name": "Phillips 66"},
    {"ticker": "PNW", "name": "Pinnacle West Capital"},
    {"ticker": "PNC", "name": "PNC Financial Services"},
    {"ticker": "PPG", "name": "PPG Industries"},
    {"ticker": "PPL", "name": "PPL Corporation"},
    {"ticker": "PFG", "name": "Principal Financial Group"},
    {"ticker": "PG", "name": "Procter & Gamble"},
    {"ticker": "PGR", "name": "Progressive Corporation"},
    {"ticker": "PLD", "name": "Prologis"},
    {"ticker": "PRU", "name": "Prudential Financial"},
    {"ticker": "PEG", "name": "Public Service Enterprise Group"},
    {"ticker": "PTC", "name": "PTC Inc."},
    {"ticker": "PSA", "name": "Public Storage"},
    {"ticker": "PHM", "name": "PulteGroup"},
    {"ticker": "PWR", "name": "Quanta Services"},
    {"ticker": "QCOM", "name": "Qualcomm"},
    {"ticker": "DGX", "name": "Quest Diagnostics"},
    {"ticker": "Q", "name": "Qnity Electronics"},
    {"ticker": "RL", "name": "Ralph Lauren Corporation"},
    {"ticker": "RJF", "name": "Raymond James Financial"},
    {"ticker": "RDDT", "name": "Reddit"},
    {"ticker": "RTX", "name": "RTX Corporation"},
    {"ticker": "O", "name": "Realty Income"},
    {"ticker": "REG", "name": "Regency Centers"},
    {"ticker": "REGN", "name": "Regeneron Pharmaceuticals"},
    {"ticker": "RF", "name": "Regions Financial Corporation"},
    {"ticker": "RSG", "name": "Republic Services"},
    {"ticker": "RMD", "name": "ResMed|"},
    {"ticker": "RVTY", "name": "Revvity"},
    {"ticker": "HOOD", "name": "Robinhood Markets"},
    {"ticker": "ROK", "name": "Rockwell Automation"},
    {"ticker": "ROL", "name": "Rollins, Inc."},
    {"ticker": "ROP", "name": "Roper Technologies"},
    {"ticker": "ROST", "name": "Ross Stores"},
    {"ticker": "RCL", "name": "Royal Caribbean Group"},
    {"ticker": "SPGI", "name": "S&P Global"},
    {"ticker": "CRM", "name": "Salesforce"},
    {"ticker": "SNDK", "name": "Sandisk"},
    {"ticker": "SBAC", "name": "SBA Communications"},
    {"ticker": "SLB", "name": "Schlumberger"},
    {"ticker": "STX", "name": "Seagate Technology"},
    {"ticker": "SRE", "name": "Sempra"},
    {"ticker": "NOW", "name": "ServiceNow"},
    {"ticker": "SHW", "name": "Sherwin-Williams"},
    {"ticker": "SPG", "name": "Simon Property Group"},
    {"ticker": "SWKS", "name": "Skyworks Solutions"},
    {"ticker": "SJM", "name": "J.M. Smucker Company (The)"},
    {"ticker": "SW", "name": "Smurfit Westrock"},
    {"ticker": "SNA", "name": "Snap-on"},
    {"ticker": "SOLV", "name": "Solventum"},
    {"ticker": "SO", "name": "Southern Company"},
    {"ticker": "LUV", "name": "Southwest Airlines"},
    {"ticker": "SWK", "name": "Stanley Black & Decker"},
    {"ticker": "SBUX", "name": "Starbucks"},
    {"ticker": "STT", "name": "State Street Corporation"},
    {"ticker": "STLD", "name": "Steel Dynamics"},
    {"ticker": "STE", "name": "Steris"},
    {"ticker": "SYK", "name": "Stryker Corporation"},
    {"ticker": "SMCI", "name": "Supermicro"},
    {"ticker": "SYF", "name": "Synchrony Financial"},
    {"ticker": "SNPS", "name": "Synopsys"},
    {"ticker": "SYY", "name": "Sysco"},
    {"ticker": "TMUS", "name": "T-Mobile US"},
    {"ticker": "TROW", "name": "T. Rowe Price"},
    {"ticker": "TTWO", "name": "Take-Two Interactive"},
    {"ticker": "TPR", "name": "Tapestry, Inc."},
    {"ticker": "TRGP", "name": "Targa Resources"},
    {"ticker": "TGT", "name": "Target Corporation"},
    {"ticker": "TEL", "name": "TE Connectivity"},
    {"ticker": "TDY", "name": "Teledyne Technologies"},
    {"ticker": "TER", "name": "Teradyne"},
    {"ticker": "TSLA", "name": "Tesla, Inc."},
    {"ticker": "TXN", "name": "Texas Instruments"},
    {"ticker": "TPL", "name": "Texas Pacific Land Corporation"},
    {"ticker": "TXT", "name": "Textron"},
    {"ticker": "TMO", "name": "Thermo Fisher Scientific"},
    {"ticker": "TJX", "name": "TJX Companies"},
    {"ticker": "TKO", "name": "TKO Group Holdings"},
    {"ticker": "TSCO", "name": "Tractor Supply"},
    {"ticker": "TT", "name": "Trane Technologies"},
    {"ticker": "TDG", "name": "TransDigm Group"},
    {"ticker": "TRV", "name": "Travelers Companies (The)"},
    {"ticker": "TRMB", "name": "Trimble Inc."},
    {"ticker": "TFC", "name": "Truist Financial"},
    {"ticker": "TYL", "name": "Tyler Technologies"},
    {"ticker": "TSN", "name": "Tyson Foods"},
    {"ticker": "USB", "name": "U.S. Bancorp"},
    {"ticker": "UBER", "name": "Uber"},
    {"ticker": "UDR", "name": "UDR, Inc."},
    {"ticker": "ULTA", "name": "Ulta Beauty"},
    {"ticker": "UNP", "name": "Union Pacific Corporation"},
    {"ticker": "UAL", "name": "United Airlines Holdings"},
    {"ticker": "UPS", "name": "United Parcel Service"},
    {"ticker": "URI", "name": "United Rentals"},
    {"ticker": "UNH", "name": "UnitedHealth Group"},
    {"ticker": "UHS", "name": "Universal Health Services"},
    {"ticker": "VLO", "name": "Valero Energy"},
    {"ticker": "VEEV", "name": "Veeva Systems"},
    {"ticker": "VTR", "name": "Ventas"},
    {"ticker": "VLTO", "name": "Veralto"},
    {"ticker": "VRSN", "name": "Verisign"},
    {"ticker": "VRSK", "name": "Verisk Analytics"},
    {"ticker": "VZ", "name": "Verizon"},
    {"ticker": "VRTX", "name": "Vertex Pharmaceuticals"},
    {"ticker": "VRT", "name": "Vertiv"},
    {"ticker": "VTRS", "name": "Viatris"},
    {"ticker": "VICI", "name": "Vici Properties"},
    {"ticker": "V", "name": "Visa Inc."},
    {"ticker": "VST", "name": "Vistra Corp."},
    {"ticker": "VMRK", "name": "Vivmark Residential"},
    {"ticker": "VMC", "name": "Vulcan Materials Company"},
    {"ticker": "WRB", "name": "W. R. Berkley Corporation"},
    {"ticker": "GWW", "name": "W. W. Grainger"},
    {"ticker": "WAB", "name": "Wabtec"},
    {"ticker": "WMT", "name": "Walmart"},
    {"ticker": "DIS", "name": "Walt Disney Company (The)"},
    {"ticker": "WBD", "name": "Warner Bros. Discovery"},
    {"ticker": "WM", "name": "Waste Management"},
    {"ticker": "WAT", "name": "Waters Corporation"},
    {"ticker": "WEC", "name": "WEC Energy Group"},
    {"ticker": "WFC", "name": "Wells Fargo"},
    {"ticker": "WELL", "name": "Welltower"},
    {"ticker": "WST", "name": "West Pharmaceutical Services"},
    {"ticker": "WDC", "name": "Western Digital"},
    {"ticker": "WY", "name": "Weyerhaeuser"},
    {"ticker": "WSM", "name": "Williams-Sonoma, Inc."},
    {"ticker": "WMB", "name": "Williams Companies"},
    {"ticker": "WTW", "name": "Willis Towers Watson"},
    {"ticker": "WDAY", "name": "Workday, Inc."},
    {"ticker": "WYNN", "name": "Wynn Resorts"},
    {"ticker": "XEL", "name": "Xcel Energy"},
    {"ticker": "XYL", "name": "Xylem Inc."},
    {"ticker": "YUM", "name": "Yum! Brands"},
    {"ticker": "ZBRA", "name": "Zebra Technologies"},
    {"ticker": "ZBH", "name": "Zimmer Biomet"},
    {"ticker": "ZTS", "name": "Zoetis"},
]


# S&P/TSX 60 (Toronto Stock Exchange, Canada) -- 60/60 constituants reels.
# Sources : Wikipedia EN "S&P/TSX 60" (composition au 31/01/2026) ET
# Wikipedia FR (composition au 12/08/2026) -- deux tableaux independants,
# dates differentes, s'accordent sur exactement les memes 60 tickers.
# Tickers Yahoo Finance (suffixe .TO) verifies individuellement via
# yfinance. Premiere entreprise canadienne suivie dans ce projet --
# devise CAD, voir INDEX_CURRENCY/FX_TICKER_TO_USD/RISK_FREE_SERIES_BY_CURRENCY.
TSX60_COMPANIES = [
    {"ticker": "AEM.TO", "name": "Agnico Eagle Mines"},
    {"ticker": "ATD.TO", "name": "Alimentation Couche-Tard"},
    {"ticker": "BMO.TO", "name": "Bank of Montreal"},
    {"ticker": "BNS.TO", "name": "Bank of Nova Scotia"},
    {"ticker": "ABX.TO", "name": "Barrick Mining Corporation"},
    {"ticker": "BCE.TO", "name": "BCE Inc."},
    {"ticker": "BAM.TO", "name": "Brookfield Asset Management"},
    {"ticker": "BN.TO", "name": "Brookfield Corporation"},
    {"ticker": "BIP-UN.TO", "name": "Brookfield Infrastructure Partners"},
    {"ticker": "CAE.TO", "name": "CAE Inc."},
    {"ticker": "CCO.TO", "name": "Cameco Corporation"},
    {"ticker": "CM.TO", "name": "Canadian Imperial Bank of Commerce"},
    {"ticker": "CNR.TO", "name": "Canadian National Railway"},
    {"ticker": "CNQ.TO", "name": "Canadian Natural Resources"},
    {"ticker": "CP.TO", "name": "Canadian Pacific Kansas City"},
    {"ticker": "CTC-A.TO", "name": "Canadian Tire"},
    {"ticker": "CCL-B.TO", "name": "CCL Industries"},
    {"ticker": "CLS.TO", "name": "Celestica"},
    {"ticker": "CVE.TO", "name": "Cenovus Energy"},
    {"ticker": "GIB-A.TO", "name": "CGI Inc."},
    {"ticker": "CSU.TO", "name": "Constellation Software"},
    {"ticker": "DOL.TO", "name": "Dollarama"},
    {"ticker": "EMA.TO", "name": "Emera"},
    {"ticker": "ENB.TO", "name": "Enbridge"},
    {"ticker": "FFH.TO", "name": "Fairfax Financial Holdings"},
    {"ticker": "FM.TO", "name": "First Quantum Minerals"},
    {"ticker": "FSV.TO", "name": "FirstService Corporation"},
    {"ticker": "FTS.TO", "name": "Fortis Inc."},
    {"ticker": "FNV.TO", "name": "Franco-Nevada Corporation"},
    {"ticker": "WN.TO", "name": "George Weston"},
    {"ticker": "GIL.TO", "name": "Gildan Activewear"},
    {"ticker": "H.TO", "name": "Hydro One"},
    {"ticker": "IMO.TO", "name": "Imperial Oil"},
    {"ticker": "IFC.TO", "name": "Intact Financial"},
    {"ticker": "K.TO", "name": "Kinross Gold"},
    {"ticker": "L.TO", "name": "Loblaw Companies"},
    {"ticker": "MG.TO", "name": "Magna International"},
    {"ticker": "MFC.TO", "name": "Manulife Financial"},
    {"ticker": "MRU.TO", "name": "Metro Inc."},
    {"ticker": "NA.TO", "name": "National Bank of Canada"},
    {"ticker": "NTR.TO", "name": "Nutrien Ltd."},
    {"ticker": "OTEX.TO", "name": "Open Text Corporation"},
    {"ticker": "PPL.TO", "name": "Pembina Pipeline"},
    {"ticker": "POW.TO", "name": "Power Corporation of Canada"},
    {"ticker": "QSR.TO", "name": "Restaurant Brands International"},
    {"ticker": "RCI-B.TO", "name": "Rogers Communications"},
    {"ticker": "RY.TO", "name": "Royal Bank of Canada"},
    {"ticker": "SAP.TO", "name": "Saputo Inc."},
    {"ticker": "SHOP.TO", "name": "Shopify Inc."},
    {"ticker": "SLF.TO", "name": "Sun Life Financial"},
    {"ticker": "SU.TO", "name": "Suncor Energy"},
    {"ticker": "TRP.TO", "name": "TC Energy Corporation"},
    {"ticker": "TECK-B.TO", "name": "Teck Resources"},
    {"ticker": "T.TO", "name": "Telus Corporation"},
    {"ticker": "TRI.TO", "name": "Thomson Reuters"},
    {"ticker": "TD.TO", "name": "Toronto-Dominion Bank"},
    {"ticker": "TOU.TO", "name": "Tourmaline Oil Corp."},
    {"ticker": "WCN.TO", "name": "Waste Connections"},
    {"ticker": "WPM.TO", "name": "Wheaton Precious Metals"},
    {"ticker": "WSP.TO", "name": "WSP Global"},
]

# S&P/ASX 200 (Australian Securities Exchange) -- 197/200 constituants
# reels (3 exclus : rachetes/delistes en 2026, voir detail dans le
# commit qui a introduit ce bloc). Source : Wikipedia "S&P/ASX 200"
# (snapshot du 05/04/2026), chaque ticker revérifié individuellement via
# yfinance -- 2 corrections trouvees pendant la verification (ASK -> SKG,
# XYX -> XYZ, coquilles Wikipedia). Premiere entreprise australienne
# suivie dans ce projet -- devise AUD.
ASX200_COMPANIES = [
    {"ticker": "360.AX", "name": "Life360"},
    {"ticker": "4DX.AX", "name": "4DMedical"},
    {"ticker": "A2M.AX", "name": "a2 Milk Company"},
    {"ticker": "AAI.AX", "name": "Alcoa"},
    {"ticker": "AFI.AX", "name": "Australian Foundation Investment Company"},
    {"ticker": "AGL.AX", "name": "AGL Energy"},
    {"ticker": "AIA.AX", "name": "Auckland International Airport Limited"},
    {"ticker": "ALD.AX", "name": "Ampol"},
    {"ticker": "ALK.AX", "name": "Alkane Resources"},
    {"ticker": "ALL.AX", "name": "Aristocrat Leisure"},
    {"ticker": "ALQ.AX", "name": "ALS"},
    {"ticker": "ALX.AX", "name": "Atlas Arteria"},
    {"ticker": "AMC.AX", "name": "Amcor"},
    {"ticker": "AMP.AX", "name": "AMP"},
    {"ticker": "ANN.AX", "name": "Ansell"},
    {"ticker": "ANZ.AX", "name": "Australia & New Zealand Banking Group"},
    {"ticker": "APA.AX", "name": "APA Group"},
    {"ticker": "APE.AX", "name": "Eagers Automotive"},
    {"ticker": "ARB.AX", "name": "ARB Corporation"},
    {"ticker": "ARG.AX", "name": "Argo Investments"},
    {"ticker": "ASB.AX", "name": "Austal"},
    {"ticker": "SKG.AX", "name": "Storage King Group"},
    {"ticker": "ASX.AX", "name": "ASX"},
    {"ticker": "AUB.AX", "name": "AUB Group"},
    {"ticker": "AZJ.AX", "name": "Aurizon"},
    {"ticker": "BEN.AX", "name": "Bendigo & Adelaide Bank"},
    {"ticker": "BFL.AX", "name": "BSP Financial Group"},
    {"ticker": "BGA.AX", "name": "Bega Cheese"},
    {"ticker": "BGL.AX", "name": "Bellevue Gold"},
    {"ticker": "BHP.AX", "name": "BHP"},
    {"ticker": "BOQ.AX", "name": "Bank of Queensland"},
    {"ticker": "BPT.AX", "name": "Beach Energy"},
    {"ticker": "BRG.AX", "name": "Breville Group"},
    {"ticker": "BSL.AX", "name": "BlueScope"},
    {"ticker": "BWP.AX", "name": "BWP Trust"},
    {"ticker": "BXB.AX", "name": "Brambles"},
    {"ticker": "CAR.AX", "name": "CAR Group"},
    {"ticker": "CBA.AX", "name": "Commonwealth Bank"},
    {"ticker": "CDA.AX", "name": "Codan"},
    {"ticker": "CEN.AX", "name": "Contact Energy"},
    {"ticker": "CGF.AX", "name": "Challenger"},
    {"ticker": "CHC.AX", "name": "Charter Hall"},
    {"ticker": "CIA.AX", "name": "Champion Iron"},
    {"ticker": "CIP.AX", "name": "Centuria Industrial REIT"},
    {"ticker": "CLW.AX", "name": "Charter Hall Long WALE REIT"},
    {"ticker": "CMM.AX", "name": "Capricorn Metals"},
    {"ticker": "CNU.AX", "name": "Chorus"},
    {"ticker": "COH.AX", "name": "Cochlear"},
    {"ticker": "COL.AX", "name": "Coles Group"},
    {"ticker": "CPU.AX", "name": "Computershare"},
    {"ticker": "CQR.AX", "name": "Charter Hall Retail REIT"},
    {"ticker": "CSC.AX", "name": "Capstone Copper"},
    {"ticker": "CSL.AX", "name": "CSL"},
    {"ticker": "CTD.AX", "name": "Corporate Travel Management"},
    {"ticker": "CWY.AX", "name": "Cleanaway"},
    {"ticker": "CYL.AX", "name": "Catalyst Metals"},
    {"ticker": "DBI.AX", "name": "Dalrymple Bay Infrastructure"},
    {"ticker": "DNL.AX", "name": "Dyno Nobel"},
    {"ticker": "DOW.AX", "name": "Downer Group"},
    {"ticker": "DRO.AX", "name": "Droneshield"},
    {"ticker": "DRR.AX", "name": "Deterra Royalties"},
    {"ticker": "DXS.AX", "name": "Dexus"},
    {"ticker": "DYL.AX", "name": "Deep Yellow"},
    {"ticker": "EBO.AX", "name": "EBOS Group"},
    {"ticker": "EDV.AX", "name": "Endeavour Group"},
    {"ticker": "EMR.AX", "name": "Emerald Resources"},
    {"ticker": "EOS.AX", "name": "Electro Optic Systems Holdings"},
    {"ticker": "EVN.AX", "name": "Evolution Mining"},
    {"ticker": "EVT.AX", "name": "EVT"},
    {"ticker": "FBU.AX", "name": "Fletcher Building"},
    {"ticker": "FLT.AX", "name": "Flight Centre Travel Group"},
    {"ticker": "FMG.AX", "name": "Fortescue"},
    {"ticker": "FPH.AX", "name": "Fisher & Paykel Healthcare"},
    {"ticker": "FRW.AX", "name": "Freightways Group"},
    {"ticker": "GDG.AX", "name": "Generation Development Group"},
    {"ticker": "GGP.AX", "name": "Greatland Resources"},
    {"ticker": "GMD.AX", "name": "Genesis Minerals"},
    {"ticker": "GMG.AX", "name": "Goodman Group"},
    {"ticker": "GNE.AX", "name": "Genesis Energy"},
    {"ticker": "GPT.AX", "name": "GPT Group"},
    {"ticker": "GQG.AX", "name": "GQG Partners"},
    {"ticker": "HDN.AX", "name": "HomeCo Daily Needs REIT"},
    {"ticker": "HUB.AX", "name": "HUB24"},
    {"ticker": "HVN.AX", "name": "Harvey Norman"},
    {"ticker": "IAG.AX", "name": "Insurance Australia Group"},
    {"ticker": "IFT.AX", "name": "Infratil"},
    {"ticker": "IGO.AX", "name": "IGO"},
    {"ticker": "ILU.AX", "name": "Iluka Resources"},
    {"ticker": "IMD.AX", "name": "IMDEX"},
    {"ticker": "JBH.AX", "name": "JB Hi-Fi"},
    {"ticker": "JHX.AX", "name": "James Hardie"},
    {"ticker": "L1G.AX", "name": "L1 Group"},
    {"ticker": "LLC.AX", "name": "Lendlease"},
    {"ticker": "LNW.AX", "name": "Light & Wonder"},
    {"ticker": "LOV.AX", "name": "Lovisa"},
    {"ticker": "LSF.AX", "name": "L1 Long Short Fund"},
    {"ticker": "LTR.AX", "name": "Liontown Resources"},
    {"ticker": "LYC.AX", "name": "Lynas Rare Earths"},
    {"ticker": "MCY.AX", "name": "Mercury NZ"},
    {"ticker": "MEZ.AX", "name": "Meridian Energy"},
    {"ticker": "MFF.AX", "name": "MFF Capital Investments"},
    {"ticker": "MFG.AX", "name": "Magellan Financial Group"},
    {"ticker": "MGR.AX", "name": "Mirvac"},
    {"ticker": "MIN.AX", "name": "Mineral Resources"},
    {"ticker": "MND.AX", "name": "Monadelphous Group"},
    {"ticker": "MPL.AX", "name": "Medibank"},
    {"ticker": "MQG.AX", "name": "Macquarie Group"},
    {"ticker": "MSB.AX", "name": "Mesoblast"},
    {"ticker": "MTS.AX", "name": "Metcash"},
    {"ticker": "MXT.AX", "name": "Metrics Master Income Trust"},
    {"ticker": "NAB.AX", "name": "National Australia Bank"},
    {"ticker": "NEM.AX", "name": "Newmont"},
    {"ticker": "NHC.AX", "name": "New Hope"},
    {"ticker": "NHF.AX", "name": "Nib"},
    {"ticker": "NIC.AX", "name": "Nickel Industries"},
    {"ticker": "NST.AX", "name": "Northern Star Resources"},
    {"ticker": "NWH.AX", "name": "NRW Holdings"},
    {"ticker": "NWL.AX", "name": "Netwealth Group"},
    {"ticker": "NWS.AX", "name": "News Corp Class B"},
    {"ticker": "NXG.AX", "name": "Nexgen Energy"},
    {"ticker": "NXT.AX", "name": "NextDC"},
    {"ticker": "OBM.AX", "name": "Ora Banda Mining"},
    {"ticker": "ORA.AX", "name": "Orora"},
    {"ticker": "ORG.AX", "name": "Origin Energy"},
    {"ticker": "ORI.AX", "name": "Orica"},
    {"ticker": "PDI.AX", "name": "Predictive Discovery"},
    {"ticker": "PDN.AX", "name": "Paladin Energy"},
    {"ticker": "PLS.AX", "name": "PLS Group"},
    {"ticker": "PME.AX", "name": "Pro Medicus"},
    {"ticker": "PMV.AX", "name": "Premier Investments"},
    {"ticker": "PNI.AX", "name": "Pinnacle Investment Management"},
    {"ticker": "PPT.AX", "name": "Perpetual"},
    {"ticker": "PRN.AX", "name": "Perenti"},
    {"ticker": "PRU.AX", "name": "Perseus Mining"},
    {"ticker": "PXA.AX", "name": "Pexa Group"},
    {"ticker": "QAN.AX", "name": "Qantas"},
    {"ticker": "QBE.AX", "name": "QBE Insurance"},
    {"ticker": "RDX.AX", "name": "Redox"},
    {"ticker": "REA.AX", "name": "REA Group"},
    {"ticker": "REG.AX", "name": "Regis Healthcare"},
    {"ticker": "REH.AX", "name": "Reece Group"},
    {"ticker": "RGN.AX", "name": "Region Group"},
    {"ticker": "RHC.AX", "name": "Ramsay Health Care"},
    {"ticker": "RIO.AX", "name": "Rio Tinto"},
    {"ticker": "RMD.AX", "name": "ResMed"},
    {"ticker": "RMS.AX", "name": "Ramelius Resources"},
    {"ticker": "RRL.AX", "name": "Regis Resources"},
    {"ticker": "RSG.AX", "name": "Resolute Mining"},
    {"ticker": "RWC.AX", "name": "Reliance Worldwide Corporation"},
    {"ticker": "RYM.AX", "name": "Ryman Healthcare"},
    {"ticker": "S32.AX", "name": "South32"},
    {"ticker": "SCG.AX", "name": "Scentre Group"},
    {"ticker": "SDF.AX", "name": "Steadfast Group"},
    {"ticker": "SEK.AX", "name": "Seek"},
    {"ticker": "SFR.AX", "name": "Sandfire Resources"},
    {"ticker": "SGH.AX", "name": "SGH"},
    {"ticker": "SGM.AX", "name": "Sims Metal"},
    {"ticker": "SGP.AX", "name": "Stockland"},
    {"ticker": "SHL.AX", "name": "Sonic Healthcare"},
    {"ticker": "SIG.AX", "name": "Sigma Healthcare"},
    {"ticker": "SMR.AX", "name": "Stanmore Resources"},
    {"ticker": "SNZ.AX", "name": "Summerset Group Holdings"},
    {"ticker": "SOL.AX", "name": "Soul Patts"},
    {"ticker": "SPK.AX", "name": "Spark New Zealand"},
    {"ticker": "STO.AX", "name": "Santos"},
    {"ticker": "SUL.AX", "name": "Super Retail Group"},
    {"ticker": "SUN.AX", "name": "Suncorp"},
    {"ticker": "TAH.AX", "name": "Tabcorp"},
    {"ticker": "TCL.AX", "name": "Transurban"},
    {"ticker": "TLC.AX", "name": "The Lottery Corporation"},
    {"ticker": "TLS.AX", "name": "Telstra"},
    {"ticker": "TLX.AX", "name": "Telix Pharmaceuticals"},
    {"ticker": "TNE.AX", "name": "TechnologyOne"},
    {"ticker": "TPG.AX", "name": "TPG Telecom"},
    {"ticker": "TUA.AX", "name": "Tuas"},
    {"ticker": "TWE.AX", "name": "Treasury Wine Estates"},
    {"ticker": "VAU.AX", "name": "Vault Minerals"},
    {"ticker": "VCX.AX", "name": "Vicinity Centres"},
    {"ticker": "VEA.AX", "name": "Viva Energy"},
    {"ticker": "VGN.AX", "name": "Virgin Australia Holdings"},
    {"ticker": "VNT.AX", "name": "Ventia Services Group"},
    {"ticker": "WAF.AX", "name": "West African Resources"},
    {"ticker": "WAM.AX", "name": "WAM Capital"},
    {"ticker": "WBC.AX", "name": "Westpac"},
    {"ticker": "WDS.AX", "name": "Woodside Energy Group"},
    {"ticker": "WES.AX", "name": "Wesfarmers"},
    {"ticker": "WGX.AX", "name": "Westgold Resources"},
    {"ticker": "WHC.AX", "name": "Whitehaven Coal"},
    {"ticker": "WLE.AX", "name": "WAM Leaders"},
    {"ticker": "WOR.AX", "name": "Worley"},
    {"ticker": "WOW.AX", "name": "Woolworths Group"},
    {"ticker": "WTC.AX", "name": "Wisetech Global"},
    {"ticker": "XRO.AX", "name": "Xero"},
    {"ticker": "XYZ.AX", "name": "Block, Inc."},
    {"ticker": "YAL.AX", "name": "Yancoal Australia"},
    {"ticker": "ZIM.AX", "name": "Zimplats Holdings"},
    {"ticker": "ZIP.AX", "name": "Zip"},
]

# Russell 2000 (petites capitalisations americaines) -- 1954 constituants
# reels sur ~1959 candidats (5 exclus, tickers invalides/delistes ;
# quelques lignes "contra"/"escrow", artefacts comptables de fonds sans
# titre reel, exclues en amont). Source : detention reelle et actuelle de
# l'ETF iShares Russell 2000 (IWM) -- panier mecanique, pas une liste
# d'ETF/ratios individuellement curee comme etf_catalog.py : chaque
# ticker revérifié par lot via yfinance (periode 5j), mais PAS verifie
# individuellement un par un vu le volume (meme logique assumee que
# Nasdaq-100, voir son commentaire plus haut -- filet de securite = le
# bandeau "sante" du frontend apres un run reel).
#
# LIMITE CONNUE ASSUMEE (2026-11-14) : aucune de ces entreprises n'est
# dans FINANCIAL_SECTOR_TICKERS -- la classification automatique par
# secteur (via yfinance .info) a echoue au moment de la construction
# (rate-limiting Yahoo sur ~1954 appels en parallele, pas une absence
# reelle de banques/assureurs dans ce panier). Consequence : une vraie
# banque/assurance de ce lot passera par extract_ratios (methodologie
# standard) au lieu d'extract_ratios_financial -- degrade proprement
# (ratios EBITDA/EBIT manquants -> None, pas de crash) mais sous-score
# potentiellement incomplet pour ces entreprises precises. A ameliorer
# dans un chantier dedie (reessayer la classification par secteur avec
# moins de parallelisme, ou un heuristique sur le nom a verifier) plutot
# que de bloquer ce chantier sur une verification parfaite immediate.
RUSSELL2000_COMPANIES = [
    {"ticker": "AADX", "name": "Applied Aerospace & Defense, Inc."},
    {"ticker": "AAMI", "name": "Acadian Asset Management Inc."},
    {"ticker": "AAP", "name": "Advance Auto Parts Inc"},
    {"ticker": "AAT", "name": "American Assets Trust, Inc."},
    {"ticker": "ABAT", "name": "AMERICAN BATTERY TECHNOLOGY Co"},
    {"ticker": "ABCB", "name": "Ameris Bancorp"},
    {"ticker": "ABEO", "name": "Abeona Therapeutics Inc."},
    {"ticker": "ABG", "name": "Asbury Automotive Group Inc"},
    {"ticker": "ABM", "name": "Abm Industries Inc"},
    {"ticker": "ABOS", "name": "Acumen Pharmaceuticals, Inc."},
    {"ticker": "ABR", "name": "Arbor Realty Trust Inc"},
    {"ticker": "ABSI", "name": "Absci Corp"},
    {"ticker": "ABUS", "name": "Arbutus Biopharma Corp"},
    {"ticker": "ABX", "name": "Abacus Global Management, Inc."},
    {"ticker": "ACAD", "name": "Acadia Pharmaceuticals Inc"},
    {"ticker": "ACCO", "name": "ACCO BRANDS Corp"},
    {"ticker": "ACDC", "name": "ProFrac Holding Corp."},
    {"ticker": "ACEL", "name": "Accel Entertainment, Inc."},
    {"ticker": "ACH", "name": "Accendra Health Inc"},
    {"ticker": "ACHC", "name": "Acadia Healthcare Company, Inc."},
    {"ticker": "ACHR", "name": "Archer Aviation Inc."},
    {"ticker": "ACIC", "name": "AMERICAN COASTAL INSURANCE Corp"},
    {"ticker": "ACIW", "name": "Aci Worldwide, Inc."},
    {"ticker": "ACLS", "name": "Axcelis Technologies Inc"},
    {"ticker": "ACMR", "name": "ACM Research, Inc."},
    {"ticker": "ACNB", "name": "Acnb Corp"},
    {"ticker": "ACR", "name": "ACRES Commercial Realty Corp."},
    {"ticker": "ACRE", "name": "Ares Commercial Real Estate Corp"},
    {"ticker": "ACRS", "name": "Aclaris Therapeutics, Inc."},
    {"ticker": "ACT", "name": "Enact Holdings, Inc."},
    {"ticker": "ACTG", "name": "Acacia Research Corp"},
    {"ticker": "ACU", "name": "Acme United Corp"},
    {"ticker": "ADAM", "name": "Adamas Trust, Inc."},
    {"ticker": "ADCT", "name": "ADC Therapeutics SA"},
    {"ticker": "ADEA", "name": "Adeia Inc."},
    {"ticker": "ADIG", "name": "Adi Global Distribution Inc."},
    {"ticker": "ADMA", "name": "Adma Biologics, Inc."},
    {"ticker": "ADNT", "name": "Adient plc"},
    {"ticker": "ADPT", "name": "Adaptive Biotechnologies Corp"},
    {"ticker": "ADTN", "name": "ADTRAN Holdings, Inc."},
    {"ticker": "ADUS", "name": "Addus HomeCare Corp"},
    {"ticker": "ADV", "name": "Advantage Solutions Inc."},
    {"ticker": "AEBI", "name": "Aebi Schmidt Holding AG"},
    {"ticker": "AEHR", "name": "Aehr Test Systems"},
    {"ticker": "AEO", "name": "American Eagle Outfitters Inc"},
    {"ticker": "AESI", "name": "Atlas Energy Solutions Inc."},
    {"ticker": "AEVA", "name": "Aeva Technologies, Inc."},
    {"ticker": "AFRI", "name": "Forafric Global PLC"},
    {"ticker": "AGEN", "name": "Agenus Inc"},
    {"ticker": "AGIO", "name": "Agios Pharmaceuticals, Inc."},
    {"ticker": "AGL", "name": "agilon health, inc."},
    {"ticker": "AGM", "name": "Federal Agricultural Mortgage Corp"},
    {"ticker": "AGNT", "name": "AGNT, Inc."},
    {"ticker": "AGX", "name": "Argan Inc"},
    {"ticker": "AGYS", "name": "Agilysys Inc"},
    {"ticker": "AHCO", "name": "AdaptHealth Corp."},
    {"ticker": "AHRT", "name": "AH Realty Trust, Inc."},
    {"ticker": "AI", "name": "C3.ai, Inc."},
    {"ticker": "AII", "name": "American Integrity Insurance Group, Inc."},
    {"ticker": "AIN", "name": "Albany International Corp"},
    {"ticker": "AIOT", "name": "Powerfleet, Inc."},
    {"ticker": "AIP", "name": "Arteris, Inc."},
    {"ticker": "AIR", "name": "Aar Corp"},
    {"ticker": "AIRJ", "name": "AirJoule Technologies Corp."},
    {"ticker": "AIRO", "name": "AIRO Group Holdings, Inc."},
    {"ticker": "AIRS", "name": "Airsculpt Technologies, Inc."},
    {"ticker": "AKBA", "name": "Akebia Therapeutics, Inc."},
    {"ticker": "AKR", "name": "Acadia Realty Trust"},
    {"ticker": "AKTS", "name": "Aktis Oncology, Inc."},
    {"ticker": "ALCO", "name": "Alico, Inc."},
    {"ticker": "ALEC", "name": "Alector, Inc."},
    {"ticker": "ALG", "name": "Alamo Group Inc"},
    {"ticker": "ALGT", "name": "Allegiant Travel CO"},
    {"ticker": "ALH", "name": "Alliance Laundry Holdings Inc."},
    {"ticker": "ALHC", "name": "Alignment Healthcare, Inc."},
    {"ticker": "ALKS", "name": "Alkermes plc."},
    {"ticker": "ALKT", "name": "Alkami Technology, Inc."},
    {"ticker": "ALLO", "name": "Allogene Therapeutics, Inc."},
    {"ticker": "ALMR", "name": "Alamar Biosciences, Inc."},
    {"ticker": "ALMS", "name": "Alumis Inc."},
    {"ticker": "ALMU", "name": "Aeluma, Inc."},
    {"ticker": "ALNT", "name": "Allient Inc"},
    {"ticker": "ALOY", "name": "Realloys Inc."},
    {"ticker": "ALRM", "name": "Alarm.com Holdings, Inc."},
    {"ticker": "ALRS", "name": "Alerus Financial Corp"},
    {"ticker": "ALT", "name": "Altimmune, Inc."},
    {"ticker": "ALTG", "name": "Alta Equipment Group Inc."},
    {"ticker": "ALTI", "name": "AlTi Global, Inc."},
    {"ticker": "ALTO", "name": "Alto Ingredients, Inc."},
    {"ticker": "ALX", "name": "Alexanders Inc"},
    {"ticker": "ALXO", "name": "Alx Oncology Holdings Inc"},
    {"ticker": "AMAL", "name": "Amalgamated Financial Corp."},
    {"ticker": "AMBA", "name": "Ambarella Inc"},
    {"ticker": "AMBP", "name": "Ardagh Metal Packaging S.A."},
    {"ticker": "AMBQ", "name": "Ambiq Micro, Inc."},
    {"ticker": "AMC", "name": "Amc Entertainment Holdings, Inc."},
    {"ticker": "AMCX", "name": "AMC Global Media Inc."},
    {"ticker": "AMLX", "name": "Amylyx Pharmaceuticals, Inc."},
    {"ticker": "AMN", "name": "Amn Healthcare Services Inc"},
    {"ticker": "AMPH", "name": "Amphastar Pharmaceuticals, Inc."},
    {"ticker": "AMPL", "name": "Amplitude, Inc."},
    {"ticker": "AMPX", "name": "Amprius Technologies, Inc."},
    {"ticker": "AMPY", "name": "Amplify Energy Corp."},
    {"ticker": "AMR", "name": "Alpha Metallurgical Resources, Inc."},
    {"ticker": "AMRC", "name": "Ameresco, Inc."},
    {"ticker": "AMRX", "name": "Amneal Pharmaceuticals, Inc."},
    {"ticker": "AMSC", "name": "American Superconductor Corp"},
    {"ticker": "AMSF", "name": "Amerisafe Inc"},
    {"ticker": "AMTB", "name": "Amerant Bancorp Inc."},
    {"ticker": "AMTX", "name": "Aemetis, Inc"},
    {"ticker": "ANAB", "name": "Anaptysbio, Inc"},
    {"ticker": "ANDE", "name": "Andersons, Inc."},
    {"ticker": "ANF", "name": "Abercrombie & Fitch Co"},
    {"ticker": "ANGI", "name": "Angi Inc."},
    {"ticker": "ANGO", "name": "Angiodynamics Inc"},
    {"ticker": "ANIK", "name": "Anika Therapeutics, Inc."},
    {"ticker": "ANIP", "name": "Ani Pharmaceuticals Inc"},
    {"ticker": "ANNX", "name": "Annexon, Inc."},
    {"ticker": "ANRO", "name": "Alto Neuroscience, Inc."},
    {"ticker": "ANTX", "name": "AN2 Therapeutics, Inc."},
    {"ticker": "AOMR", "name": "Angel Oak Mortgage REIT, Inc."},
    {"ticker": "AORT", "name": "Artivion, Inc."},
    {"ticker": "AOSL", "name": "ALPHA & OMEGA SEMICONDUCTOR Ltd"},
    {"ticker": "AP", "name": "Ampco Pittsburgh Corp"},
    {"ticker": "APAM", "name": "Artisan Partners Asset Management Inc."},
    {"ticker": "APC", "name": "ARKO Petroleum Corp."},
    {"ticker": "APEI", "name": "American Public Education Inc"},
    {"ticker": "APLE", "name": "Apple Hospitality REIT, Inc."},
    {"ticker": "APMD", "name": "Apnimed, Inc."},
    {"ticker": "APOG", "name": "Apogee Enterprises, Inc."},
    {"ticker": "APPN", "name": "Appian Corp"},
    {"ticker": "APPS", "name": "Digital Turbine, Inc."},
    {"ticker": "AQST", "name": "Aquestive Therapeutics, Inc."},
    {"ticker": "ARCB", "name": "Arcbest Corp"},
    {"ticker": "ARCT", "name": "Arcturus Therapeutics Holdings Inc."},
    {"ticker": "ARDT", "name": "Ardent Health, Inc."},
    {"ticker": "ARDX", "name": "Ardelyx, Inc."},
    {"ticker": "AREC", "name": "American Resources Corp"},
    {"ticker": "ARHS", "name": "Arhaus, Inc."},
    {"ticker": "ARKO", "name": "ARKO Corp."},
    {"ticker": "ARL", "name": "American Realty Investors Inc"},
    {"ticker": "ARLO", "name": "Arlo Technologies, Inc."},
    {"ticker": "ARMP", "name": "Armata Pharmaceuticals, Inc."},
    {"ticker": "AROC", "name": "Archrock, Inc."},
    {"ticker": "AROW", "name": "Arrow Financial Corp"},
    {"ticker": "ARQT", "name": "Arcutis Biotherapeutics, Inc."},
    {"ticker": "ARR", "name": "Armour Residential REIT, Inc."},
    {"ticker": "ARRY", "name": "Array Technologies, Inc."},
    {"ticker": "ARTV", "name": "Artiva Biotherapeutics, Inc."},
    {"ticker": "ARVN", "name": "Arvinas, Inc."},
    {"ticker": "ARX", "name": "Accelerant Holdings"},
    {"ticker": "ASAN", "name": "Asana, Inc."},
    {"ticker": "ASB", "name": "Associated Banc-Corp"},
    {"ticker": "ASC", "name": "Ardmore Shipping Corp"},
    {"ticker": "ASH", "name": "Ashland Inc."},
    {"ticker": "ASIC", "name": "Ategrity Specialty Insurance Co Holdings"},
    {"ticker": "ASIX", "name": "AdvanSix Inc."},
    {"ticker": "ASLE", "name": "AerSale Corp"},
    {"ticker": "ASMB", "name": "Assembly Biosciences, Inc."},
    {"ticker": "ASO", "name": "Academy Sports & Outdoors, Inc."},
    {"ticker": "ASPI", "name": "ASP Isotopes Inc."},
    {"ticker": "ASPN", "name": "Aspen Aerogels Inc"},
    {"ticker": "ASST", "name": "Strive, Inc."},
    {"ticker": "ASTE", "name": "Astec Industries Inc"},
    {"ticker": "ASTH", "name": "Astrana Health, Inc."},
    {"ticker": "ASUR", "name": "Asure Software Inc"},
    {"ticker": "ASYS", "name": "Amtech Systems Inc"},
    {"ticker": "ATEC", "name": "Alphatec Holdings, Inc."},
    {"ticker": "ATEN", "name": "A10 Networks, Inc."},
    {"ticker": "ATEX", "name": "Anterix Inc."},
    {"ticker": "ATLC", "name": "Atlanticus Holdings Corp"},
    {"ticker": "ATLO", "name": "Ames National Corp"},
    {"ticker": "ATMU", "name": "Atmus Filtration Technologies Inc."},
    {"ticker": "ATNI", "name": "ATN International, Inc."},
    {"ticker": "ATOM", "name": "Atomera Inc"},
    {"ticker": "ATRC", "name": "AtriCure, Inc."},
    {"ticker": "ATRO", "name": "Astronics Corp"},
    {"ticker": "AUB", "name": "Atlantic Union Bankshares Corp"},
    {"ticker": "AUPH", "name": "Aurinia Pharmaceuticals Inc."},
    {"ticker": "AURA", "name": "Aura Biosciences, Inc."},
    {"ticker": "AVA", "name": "Avista Corp"},
    {"ticker": "AVAH", "name": "Aveanna Healthcare Holdings, Inc."},
    {"ticker": "AVBC", "name": "Avidia Bancorp, Inc."},
    {"ticker": "AVBH", "name": "Avidbank Holdings, Inc."},
    {"ticker": "AVBP", "name": "ArriVent BioPharma, Inc."},
    {"ticker": "AVEX", "name": "AEVEX Corp."},
    {"ticker": "AVIR", "name": "Atea Pharmaceuticals, Inc."},
    {"ticker": "AVLN", "name": "Avalyn Pharma Inc."},
    {"ticker": "AVNT", "name": "Avient Corp"},
    {"ticker": "AVNW", "name": "Aviat Networks, Inc."},
    {"ticker": "AVO", "name": "Mission Produce, Inc."},
    {"ticker": "AVPT", "name": "AvePoint, Inc."},
    {"ticker": "AVR", "name": "Anteris Technologies Global Corp."},
    {"ticker": "AVTX", "name": "Avalo Therapeutics, Inc."},
    {"ticker": "AVXL", "name": "Anavex Life Sciences Corp."},
    {"ticker": "AWR", "name": "American States Water Co"},
    {"ticker": "AX", "name": "Axos Financial, Inc."},
    {"ticker": "AXGN", "name": "Axogen, Inc."},
    {"ticker": "AXTI", "name": "Axt Inc"},
    {"ticker": "AZTA", "name": "Azenta, Inc."},
    {"ticker": "AZZ", "name": "Azz Inc"},
    {"ticker": "BALY", "name": "Bally's Corp"},
    {"ticker": "BANC", "name": "Banc Of California, Inc."},
    {"ticker": "BAND", "name": "Bandwidth Inc."},
    {"ticker": "BANF", "name": "Bancfirst Corp"},
    {"ticker": "BANR", "name": "Banner Corp"},
    {"ticker": "BATRA", "name": "Atlanta Braves Holdings, Inc."},
    {"ticker": "BATRK", "name": "Atlanta Braves Holdings, Inc."},
    {"ticker": "BBAI", "name": "BigBear.ai Holdings, Inc."},
    {"ticker": "BBCP", "name": "Concrete Pumping Holdings, Inc."},
    {"ticker": "BBNX", "name": "Beta Bionics, Inc."},
    {"ticker": "BBSI", "name": "Barrett Business Services Inc"},
    {"ticker": "BBT", "name": "Beacon Financial Corp"},
    {"ticker": "BBUC", "name": "Brookfield Business Corp"},
    {"ticker": "BBW", "name": "Build-A-Bear Workshop Inc"},
    {"ticker": "BCAL", "name": "California BanCorp CA"},
    {"ticker": "BCAX", "name": "Bicara Therapeutics Inc."},
    {"ticker": "BCBP", "name": "Bcb Bancorp Inc"},
    {"ticker": "BCC", "name": "BOISE CASCADE Co"},
    {"ticker": "BCML", "name": "BayCom Corp"},
    {"ticker": "BCO", "name": "Brinks Co"},
    {"ticker": "BCPC", "name": "Balchem Corp"},
    {"ticker": "BCRX", "name": "Biocryst Pharmaceuticals Inc"},
    {"ticker": "BDC", "name": "Belden Inc."},
    {"ticker": "BDN", "name": "Brandywine Realty Trust"},
    {"ticker": "BDTX", "name": "Black Diamond Therapeutics, Inc."},
    {"ticker": "BEAM", "name": "Beam Therapeutics Inc."},
    {"ticker": "BELFA", "name": "Bel Fuse Inc"},
    {"ticker": "BELFB", "name": "Bel Fuse Inc"},
    {"ticker": "BETA", "name": "BETA Technologies, Inc."},
    {"ticker": "BETR", "name": "Better Home & Finance Holding Co"},
    {"ticker": "BFC", "name": "Bank First Corp"},
    {"ticker": "BFH", "name": "Bread Financial Holdings, Inc."},
    {"ticker": "BFLY", "name": "Butterfly Network, Inc."},
    {"ticker": "BFS", "name": "Saul Centers, Inc."},
    {"ticker": "BFST", "name": "Business First Bancshares, Inc."},
    {"ticker": "BGC", "name": "BGC Group, Inc."},
    {"ticker": "BGS", "name": "B&G Foods, Inc."},
    {"ticker": "BH", "name": "Biglari Holdings Inc."},
    {"ticker": "BH-A", "name": "Biglari Holdings Inc."},
    {"ticker": "BHB", "name": "Bar Harbor Bankshares"},
    {"ticker": "BHE", "name": "Benchmark Electronics Inc"},
    {"ticker": "BHR", "name": "Braemar Hotels & Resorts Inc."},
    {"ticker": "BHRB", "name": "Burke & Herbert Financial Services Corp."},
    {"ticker": "BHVN", "name": "Biohaven Ltd."},
    {"ticker": "BIOA", "name": "BioAge Labs, Inc."},
    {"ticker": "BIPC", "name": "Brookfield Infrastructure Corp"},
    {"ticker": "BJRI", "name": "BJs RESTAURANTS INC"},
    {"ticker": "BKD", "name": "Brookdale Senior Living Inc."},
    {"ticker": "BKE", "name": "Buckle Inc"},
    {"ticker": "BKH", "name": "Black Hills Corp"},
    {"ticker": "BKKT", "name": "Bakkt, Inc."},
    {"ticker": "BKSY", "name": "BlackSky Technology Inc."},
    {"ticker": "BKTI", "name": "BK Technologies Corp"},
    {"ticker": "BKU", "name": "BankUnited, Inc."},
    {"ticker": "BKV", "name": "BKV Corp"},
    {"ticker": "BL", "name": "Blackline, Inc."},
    {"ticker": "BLBD", "name": "Blue Bird Corp"},
    {"ticker": "BLKB", "name": "Blackbaud Inc"},
    {"ticker": "BLMN", "name": "Bloomin' Brands, Inc."},
    {"ticker": "BLND", "name": "Blend Labs, Inc."},
    {"ticker": "BLX", "name": "Bladex, Inc."},
    {"ticker": "BLZE", "name": "Backblaze, Inc."},
    {"ticker": "BMBL", "name": "Bumble Inc."},
    {"ticker": "BMI", "name": "Badger Meter Inc"},
    {"ticker": "BMRC", "name": "Bank of Marin Bancorp"},
    {"ticker": "BNAI", "name": "Brand Engagement Network Inc."},
    {"ticker": "BNED", "name": "Barnes & Noble Education, Inc."},
    {"ticker": "BNL", "name": "Broadstone Net Lease, Inc."},
    {"ticker": "BNTC", "name": "Benitec Biopharma Inc."},
    {"ticker": "BOBS", "name": "Bob's Discount Furniture, Inc."},
    {"ticker": "BOC", "name": "BOSTON OMAHA Corp"},
    {"ticker": "BOH", "name": "Bank Of Hawaii Corp"},
    {"ticker": "BOOT", "name": "Boot Barn Holdings, Inc."},
    {"ticker": "BORR", "name": "Borr Drilling Ltd"},
    {"ticker": "BOW", "name": "Bowhead Specialty Holdings Inc."},
    {"ticker": "BOX", "name": "Box Inc"},
    {"ticker": "BPRN", "name": "Princeton Bancorp, Inc."},
    {"ticker": "BRBR", "name": "Bellring Brands, Inc."},
    {"ticker": "BRBS", "name": "Blue Ridge Bankshares, Inc."},
    {"ticker": "BRCB", "name": "Black Rock Coffee Bar, Inc."},
    {"ticker": "BRCC", "name": "BRC Inc."},
    {"ticker": "BRSL", "name": "Brightstar Lottery PLC"},
    {"ticker": "BRSP", "name": "BrightSpire Capital, Inc."},
    {"ticker": "BRT", "name": "BRT Apartments Corp."},
    {"ticker": "BRUN", "name": "Boost Run Inc."},
    {"ticker": "BRZE", "name": "Braze, Inc."},
    {"ticker": "BSRR", "name": "Sierra Bancorp"},
    {"ticker": "BSVN", "name": "Bank7 Corp."},
    {"ticker": "BTBT", "name": "Bit Digital, Inc"},
    {"ticker": "BTDR", "name": "Bitdeer Technologies Group"},
    {"ticker": "BTSG", "name": "BrightSpring Health Services, Inc."},
    {"ticker": "BTU", "name": "Peabody Energy Corp"},
    {"ticker": "BULL", "name": "Webull Corp"},
    {"ticker": "BUR", "name": "Burford Capital Ltd"},
    {"ticker": "BUSE", "name": "First Busey Corp"},
    {"ticker": "BV", "name": "BrightView Holdings, Inc."},
    {"ticker": "BVFL", "name": "BV Financial, Inc."},
    {"ticker": "BVS", "name": "Bioventus Inc."},
    {"ticker": "BW", "name": "Babcock & Wilcox Enterprises, Inc."},
    {"ticker": "BWB", "name": "Bridgewater Bancshares Inc"},
    {"ticker": "BWFG", "name": "Bankwell Financial Group, Inc."},
    {"ticker": "BWIN", "name": "Baldwin Insurance Group, Inc."},
    {"ticker": "BXC", "name": "BlueLinx Holdings Inc."},
    {"ticker": "BXDC", "name": "Blackstone Digital Infrastructure Trust Inc."},
    {"ticker": "BXMT", "name": "Blackstone Mortgage Trust, Inc."},
    {"ticker": "BY", "name": "Byline Bancorp, Inc."},
    {"ticker": "BZAI", "name": "Blaize Holdings, Inc."},
    {"ticker": "CABA", "name": "Cabaletta Bio, Inc."},
    {"ticker": "CABO", "name": "Cable One, Inc."},
    {"ticker": "CAC", "name": "Camden National Corp"},
    {"ticker": "CADL", "name": "Candel Therapeutics, Inc."},
    {"ticker": "CAKE", "name": "Cheesecake Factory Inc"},
    {"ticker": "CAL", "name": "Caleres Inc"},
    {"ticker": "CALM", "name": "Cal-Maine Foods Inc"},
    {"ticker": "CALX", "name": "Calix, Inc"},
    {"ticker": "CALY", "name": "Callaway Golf Co"},
    {"ticker": "CAMP", "name": "Camp4 Therapeutics Corp"},
    {"ticker": "CAPR", "name": "Capricor Therapeutics, Inc."},
    {"ticker": "CARE", "name": "Carter Bankshares, Inc."},
    {"ticker": "CARG", "name": "CarGurus, Inc."},
    {"ticker": "CARL", "name": "Carlsmed, Inc."},
    {"ticker": "CARS", "name": "Cars.com Inc."},
    {"ticker": "CASH", "name": "Pathward Financial, Inc."},
    {"ticker": "CASK", "name": "Sempreon, Inc"},
    {"ticker": "CASS", "name": "Cass Information Systems Inc"},
    {"ticker": "CATX", "name": "Perspective Therapeutics, Inc."},
    {"ticker": "CATY", "name": "Cathay General Bancorp"},
    {"ticker": "CBAN", "name": "Colony Bankcorp Inc"},
    {"ticker": "CBFV", "name": "CB Financial Services, Inc."},
    {"ticker": "CBIO", "name": "Crescent Biopharma, Inc."},
    {"ticker": "CBK", "name": "Commercial Bancgroup, Inc."},
    {"ticker": "CBL", "name": "Cbl & Associates Properties Inc"},
    {"ticker": "CBLL", "name": "Ceribell, Inc."},
    {"ticker": "CBNA", "name": "Chain Bridge Bancorp Inc"},
    {"ticker": "CBNK", "name": "Capital Bancorp Inc"},
    {"ticker": "CBRL", "name": "Cracker Barrel Old Country Store, Inc"},
    {"ticker": "CBT", "name": "Cabot Corp"},
    {"ticker": "CBU", "name": "Community Financial System, Inc."},
    {"ticker": "CC", "name": "Chemours Co"},
    {"ticker": "CCB", "name": "Coastal Financial Corp"},
    {"ticker": "CCBG", "name": "Capital City Bank Group Inc"},
    {"ticker": "CCCC", "name": "C4 Therapeutics, Inc."},
    {"ticker": "CCNE", "name": "Cnb Financial Corp"},
    {"ticker": "CCOI", "name": "Cogent Communications Holdings, Inc."},
    {"ticker": "CCS", "name": "Century Communities, Inc."},
    {"ticker": "CCSI", "name": "Consensus Cloud Solutions, Inc."},
    {"ticker": "CD", "name": "Chaince Digital Holdings Inc."},
    {"ticker": "CDNA", "name": "CareDx, Inc."},
    {"ticker": "CDNL", "name": "Cardinal Infrastructure Group Inc."},
    {"ticker": "CDP", "name": "Copt Defense Properties"},
    {"ticker": "CDRE", "name": "Cadre Holdings, Inc."},
    {"ticker": "CDXS", "name": "Codexis, Inc."},
    {"ticker": "CDZI", "name": "Cadiz Inc"},
    {"ticker": "CECO", "name": "Ceco Environmental Corp"},
    {"ticker": "CELC", "name": "Celcuity Inc."},
    {"ticker": "CENT", "name": "Central Garden & Pet Co"},
    {"ticker": "CENTA", "name": "Central Garden & Pet Co"},
    {"ticker": "CENX", "name": "Century Aluminum Co"},
    {"ticker": "CERS", "name": "Cerus Corp"},
    {"ticker": "CERT", "name": "Certara, Inc."},
    {"ticker": "CEVA", "name": "Ceva Inc"},
    {"ticker": "CFBK", "name": "Cf Bankshares Inc."},
    {"ticker": "CFFI", "name": "C & F Financial Corp"},
    {"ticker": "CFFN", "name": "Capitol Federal Financial, Inc."},
    {"ticker": "CGEM", "name": "Cullinan Therapeutics, Inc."},
    {"ticker": "CGON", "name": "CG Oncology, Inc."},
    {"ticker": "CHCI", "name": "Comstock Holding Companies, Inc."},
    {"ticker": "CHCO", "name": "City Holding Co"},
    {"ticker": "CHCT", "name": "Community Healthcare Trust Inc"},
    {"ticker": "CHEF", "name": "Chefs' Warehouse, Inc."},
    {"ticker": "CHMG", "name": "Chemung Financial Corp"},
    {"ticker": "CHPT", "name": "ChargePoint Holdings, Inc."},
    {"ticker": "CHRS", "name": "Coherus Oncology, Inc."},
    {"ticker": "CIA", "name": "Citizens, Inc."},
    {"ticker": "CIFR", "name": "Cipher Digital Inc."},
    {"ticker": "CIM", "name": "Chimera Investment Corp"},
    {"ticker": "CIVB", "name": "Civista Bancshares, Inc."},
    {"ticker": "CIX", "name": "Compx International Inc"},
    {"ticker": "CLB", "name": "Core Laboratories Inc."},
    {"ticker": "CLBK", "name": "Columbia Financial, Inc."},
    {"ticker": "CLDT", "name": "Chatham Lodging Trust"},
    {"ticker": "CLDX", "name": "Celldex Therapeutics, Inc."},
    {"ticker": "CLFD", "name": "Clearfield, Inc."},
    {"ticker": "CLMB", "name": "Climb Global Solutions, Inc."},
    {"ticker": "CLMT", "name": "Calumet, Inc."},
    {"ticker": "CLNE", "name": "Clean Energy Fuels Corp."},
    {"ticker": "CLOV", "name": "Clover Health Investments, Corp."},
    {"ticker": "CLPT", "name": "ClearPoint Neuro, Inc."},
    {"ticker": "CLSK", "name": "Cleanspark, Inc."},
    {"ticker": "CLVT", "name": "Clarivate PLC"},
    {"ticker": "CLW", "name": "Clearwater Paper Corp"},
    {"ticker": "CLYM", "name": "Climb Bio, Inc."},
    {"ticker": "CMC", "name": "COMMERCIAL METALS Co"},
    {"ticker": "CMCL", "name": "Caledonia Mining Corp Plc"},
    {"ticker": "CMCO", "name": "Columbus Mckinnon Corp"},
    {"ticker": "CMDB", "name": "Costamare Bulkers Holdings Ltd"},
    {"ticker": "CMP", "name": "Compass Minerals International Inc"},
    {"ticker": "CMPR", "name": "CIMPRESS plc"},
    {"ticker": "CMPX", "name": "Compass Therapeutics, Inc."},
    {"ticker": "CMRC", "name": "Commerce.com, Inc."},
    {"ticker": "CMRE", "name": "Costamare Inc."},
    {"ticker": "CMT", "name": "Core Molding Technologies Inc"},
    {"ticker": "CMTG", "name": "Claros Mortgage Trust, Inc."},
    {"ticker": "CMTV", "name": "Community Bancorp"},
    {"ticker": "CNDT", "name": "CONDUENT Inc"},
    {"ticker": "CNK", "name": "Cinemark Holdings, Inc."},
    {"ticker": "CNMD", "name": "CONMED Corp"},
    {"ticker": "CNNE", "name": "Cannae Holdings, Inc."},
    {"ticker": "CNO", "name": "CNO Financial Group, Inc."},
    {"ticker": "CNOB", "name": "ConnectOne Bancorp, Inc."},
    {"ticker": "CNR", "name": "Core Natural Resources, Inc."},
    {"ticker": "CNS", "name": "Cohen & Steers, Inc."},
    {"ticker": "CNTB", "name": "Connect Biopharma Holdings Ltd"},
    {"ticker": "CNTN", "name": "Canton Strategic Holdings, Inc."},
    {"ticker": "CNTX", "name": "Context Therapeutics Inc."},
    {"ticker": "CNX", "name": "CNX Resources Corp"},
    {"ticker": "CNXC", "name": "Concentrix Corp"},
    {"ticker": "CNXN", "name": "Pc Connection Inc"},
    {"ticker": "COAG", "name": "Hemab Therapeutics Holdings, Inc."},
    {"ticker": "COCO", "name": "Vita Coco Company, Inc."},
    {"ticker": "CODI", "name": "Compass Diversified Holdings"},
    {"ticker": "COFS", "name": "Choiceone Financial Services Inc"},
    {"ticker": "COGT", "name": "Cogent Biosciences, Inc."},
    {"ticker": "COHU", "name": "Cohu Inc"},
    {"ticker": "COLL", "name": "Collegium Pharmaceutical, Inc"},
    {"ticker": "COMP", "name": "Compass, Inc."},
    {"ticker": "CON", "name": "Concentra Group Holdings Parent, Inc."},
    {"ticker": "CORZ", "name": "Core Scientific, Inc."},
    {"ticker": "COSO", "name": "CoastalSouth Bancshares, Inc."},
    {"ticker": "COTY", "name": "Coty Inc."},
    {"ticker": "COUR", "name": "Coursera, Inc."},
    {"ticker": "CPF", "name": "Central Pacific Financial Corp"},
    {"ticker": "CPK", "name": "Chesapeake Utilities Corp"},
    {"ticker": "CPRI", "name": "Capri Holdings Ltd"},
    {"ticker": "CPS", "name": "Cooper-Standard Holdings Inc."},
    {"ticker": "CPSS", "name": "Consumer Portfolio Services, Inc."},
    {"ticker": "CRAI", "name": "Cra International, Inc."},
    {"ticker": "CRBP", "name": "Corbus Pharmaceuticals Holdings, Inc."},
    {"ticker": "CRBU", "name": "Caribou Biosciences, Inc."},
    {"ticker": "CRC", "name": "California Resources Corp"},
    {"ticker": "CRCT", "name": "Cricut, Inc."},
    {"ticker": "CRD-A", "name": "Crawford & Co"},
    {"ticker": "CRGY", "name": "Crescent Energy Co"},
    {"ticker": "CRI", "name": "Carters Inc"},
    {"ticker": "CRK", "name": "Comstock Resources Inc"},
    {"ticker": "CRMD", "name": "CorMedix Inc."},
    {"ticker": "CRML", "name": "Critical Metals Corp."},
    {"ticker": "CRNC", "name": "Cerence Inc."},
    {"ticker": "CRSP", "name": "CRISPR Therapeutics AG"},
    {"ticker": "CRSR", "name": "Corsair Gaming, Inc."},
    {"ticker": "CRVL", "name": "Corvel Corp"},
    {"ticker": "CRVS", "name": "Corvus Pharmaceuticals, Inc."},
    {"ticker": "CSIQ", "name": "Canadian Solar Inc."},
    {"ticker": "CSQR", "name": "Csquare, Inc."},
    {"ticker": "CSR", "name": "Centerspace"},
    {"ticker": "CSTL", "name": "Castle Biosciences Inc"},
    {"ticker": "CSTM", "name": "Constellium SE"},
    {"ticker": "CSV", "name": "Carriage Services Inc"},
    {"ticker": "CSW", "name": "Csw Industrials, Inc."},
    {"ticker": "CTBI", "name": "Community Trust Bancorp Inc"},
    {"ticker": "CTEV", "name": "Claritev Corp"},
    {"ticker": "CTGO", "name": "Contango Silver & Gold Inc."},
    {"ticker": "CTKB", "name": "Cytek Biosciences, Inc."},
    {"ticker": "CTMX", "name": "CytomX Therapeutics, Inc."},
    {"ticker": "CTNM", "name": "Contineum Therapeutics, Inc."},
    {"ticker": "CTO", "name": "CTO Realty Growth, Inc."},
    {"ticker": "CTOS", "name": "Custom Truck One Source, Inc."},
    {"ticker": "CTRE", "name": "CareTrust REIT, Inc."},
    {"ticker": "CTRI", "name": "Centuri Holdings, Inc."},
    {"ticker": "CTRN", "name": "Citi Trends Inc"},
    {"ticker": "CTS", "name": "Cts Corp"},
    {"ticker": "CUBI", "name": "Customers Bancorp, Inc."},
    {"ticker": "CURB", "name": "Curbline Properties Corp."},
    {"ticker": "CURI", "name": "CuriosityStream Inc."},
    {"ticker": "CURV", "name": "Torrid Holdings Inc."},
    {"ticker": "CV", "name": "CapsoVision, Inc"},
    {"ticker": "CVBF", "name": "Cvb Financial Corp"},
    {"ticker": "CVCO", "name": "Cavco Industries, Inc."},
    {"ticker": "CVEO", "name": "Civeo Corp"},
    {"ticker": "CVGI", "name": "Commercial Vehicle Group, Inc."},
    {"ticker": "CVI", "name": "Cvr Energy Inc"},
    {"ticker": "CVLG", "name": "Covenant Logistics Group, Inc."},
    {"ticker": "CVLT", "name": "Commvault Systems Inc"},
    {"ticker": "CVRX", "name": "CVRx, Inc."},
    {"ticker": "CVSA", "name": "Covista Inc."},
    {"ticker": "CWBC", "name": "Community West Bancshares"},
    {"ticker": "CWCO", "name": "Consolidated Water Co. Ltd."},
    {"ticker": "CWH", "name": "Camping World Holdings, Inc."},
    {"ticker": "CWK", "name": "Cushman & Wakefield Ltd."},
    {"ticker": "CWST", "name": "Casella Waste Systems Inc"},
    {"ticker": "CWT", "name": "California Water Service Group"},
    {"ticker": "CXDO", "name": "Crexendo, Inc."},
    {"ticker": "CXM", "name": "Sprinklr, Inc."},
    {"ticker": "CXT", "name": "Crane NXT, Co."},
    {"ticker": "CXW", "name": "CoreCivic, Inc."},
    {"ticker": "CYH", "name": "Community Health Systems Inc"},
    {"ticker": "CYRX", "name": "Cryoport, Inc."},
    {"ticker": "CYTK", "name": "Cytokinetics Inc"},
    {"ticker": "CZFS", "name": "Citizens Financial Services Inc"},
    {"ticker": "CZNC", "name": "Citizens & Northern Corp"},
    {"ticker": "CZWI", "name": "Citizens Community Bancorp Inc."},
    {"ticker": "DAKT", "name": "Daktronics Inc"},
    {"ticker": "DAN", "name": "DANA Inc"},
    {"ticker": "DAVE", "name": "Dave Inc."},
    {"ticker": "DBD", "name": "DIEBOLD NIXDORF, Inc"},
    {"ticker": "DBI", "name": "Designer Brands Inc."},
    {"ticker": "DC", "name": "Dakota Gold Corp."},
    {"ticker": "DCH", "name": "Dauch Corp"},
    {"ticker": "DCO", "name": "Ducommun Inc"},
    {"ticker": "DCOM", "name": "Dime Commercial Bancshares, Inc."},
    {"ticker": "DCTH", "name": "Delcath Systems, Inc."},
    {"ticker": "DDD", "name": "3D Systems Corp"},
    {"ticker": "DEA", "name": "Easterly Government Properties, Inc."},
    {"ticker": "DEC", "name": "Diversified Energy Co"},
    {"ticker": "DEI", "name": "Douglas Emmett Inc"},
    {"ticker": "DFH", "name": "Dream Finders Homes, Inc."},
    {"ticker": "DFIN", "name": "Donnelley Financial Solutions, Inc."},
    {"ticker": "DFTX", "name": "Definium Therapeutics, Inc."},
    {"ticker": "DGICA", "name": "Donegal Group Inc"},
    {"ticker": "DGII", "name": "Digi International Inc"},
    {"ticker": "DHC", "name": "Diversified Healthcare Trust"},
    {"ticker": "DHT", "name": "DHT Holdings, Inc."},
    {"ticker": "DIBS", "name": "1stdibs.com, Inc."},
    {"ticker": "DIN", "name": "Dine Brands Global, Inc."},
    {"ticker": "DIOD", "name": "Diodes Inc"},
    {"ticker": "DJCO", "name": "Daily Journal Corp"},
    {"ticker": "DJT", "name": "Trump Media & Technology Group Corp."},
    {"ticker": "DK", "name": "Delek US Holdings, Inc."},
    {"ticker": "DLO", "name": "dLocal Ltd"},
    {"ticker": "DLX", "name": "Deluxe Corp"},
    {"ticker": "DMAC", "name": "DiaMedica Therapeutics Inc."},
    {"ticker": "DMC", "name": "Del Monte Corp"},
    {"ticker": "DMRA", "name": "Damora Therapeutics, Inc."},
    {"ticker": "DMRC", "name": "Digimarc Corp"},
    {"ticker": "DNA", "name": "Ginkgo Bioworks Holdings, Inc."},
    {"ticker": "DNLI", "name": "Denali Therapeutics Inc."},
    {"ticker": "DNOW", "name": "DNOW Inc."},
    {"ticker": "DNTH", "name": "Dianthus Therapeutics, Inc."},
    {"ticker": "DNUT", "name": "Krispy Kreme, Inc."},
    {"ticker": "DOLE", "name": "Dole plc"},
    {"ticker": "DORM", "name": "Dorman Products, Inc."},
    {"ticker": "DOUG", "name": "Douglas Elliman Inc."},
    {"ticker": "DRH", "name": "DiamondRock Hospitality Co"},
    {"ticker": "DRUG", "name": "Bright Minds Biosciences Inc."},
    {"ticker": "DRVN", "name": "Driven Brands Holdings Inc."},
    {"ticker": "DSGN", "name": "Design Therapeutics, Inc."},
    {"ticker": "DSGR", "name": "Distribution Solutions Group, Inc."},
    {"ticker": "DSP", "name": "Viant Technology Inc."},
    {"ticker": "DTIL", "name": "Precision Biosciences Inc"},
    {"ticker": "DUOT", "name": "Duos Technologies Group, Inc."},
    {"ticker": "DV", "name": "DoubleVerify Holdings, Inc."},
    {"ticker": "DX", "name": "Dynex Capital Inc"},
    {"ticker": "DXC", "name": "DXC Technology Co"},
    {"ticker": "DXPE", "name": "Dxp Enterprises Inc"},
    {"ticker": "DYN", "name": "Dyne Therapeutics, Inc."},
    {"ticker": "EAF", "name": "Graftech International Ltd"},
    {"ticker": "EAT", "name": "Brinker International, Inc"},
    {"ticker": "EBC", "name": "Eastern Bankshares, Inc."},
    {"ticker": "EBF", "name": "Ennis, Inc."},
    {"ticker": "EBMT", "name": "Eagle Bancorp Montana, Inc."},
    {"ticker": "EBS", "name": "Emergent BioSolutions Inc."},
    {"ticker": "ECBK", "name": "ECB Bancorp, Inc."},
    {"ticker": "ECPG", "name": "Encore Capital Group Inc"},
    {"ticker": "ECVT", "name": "Ecovyst Inc."},
    {"ticker": "EDIT", "name": "Editas Medicine, Inc."},
    {"ticker": "EE", "name": "Excelerate Energy, Inc."},
    {"ticker": "EFC", "name": "Ellington Financial Inc."},
    {"ticker": "EFOR", "name": "Everforth Inc"},
    {"ticker": "EFSC", "name": "Enterprise Financial Services Corp"},
    {"ticker": "EFSI", "name": "Eagle Financial Services Inc"},
    {"ticker": "EGAN", "name": "EGAIN Corp"},
    {"ticker": "EGBN", "name": "Eagle Bancorp Inc"},
    {"ticker": "EGHT", "name": "8X8 Inc"},
    {"ticker": "EGY", "name": "Vaalco Energy Inc"},
    {"ticker": "EIG", "name": "Employers Holdings, Inc."},
    {"ticker": "EIKN", "name": "Eikon Therapeutics, Inc."},
    {"ticker": "ELA", "name": "Envela Corp"},
    {"ticker": "ELDN", "name": "Eledon Pharmaceuticals, Inc."},
    {"ticker": "ELE", "name": "Elemental Royalty Corp"},
    {"ticker": "ELMD", "name": "Electromed, Inc."},
    {"ticker": "ELMT", "name": "Elmet Group Co."},
    {"ticker": "ELTX", "name": "Elicio Therapeutics, Inc."},
    {"ticker": "ELVN", "name": "Enliven Therapeutics, Inc."},
    {"ticker": "EMBC", "name": "Embecta Corp."},
    {"ticker": "ENOV", "name": "Enovis CORP"},
    {"ticker": "ENR", "name": "Energizer Holdings, Inc."},
    {"ticker": "ENS", "name": "EnerSys"},
    {"ticker": "ENTA", "name": "Enanta Pharmaceuticals Inc"},
    {"ticker": "ENVA", "name": "Enova International, Inc."},
    {"ticker": "ENVX", "name": "Enovix Corp"},
    {"ticker": "EOLS", "name": "Evolus, Inc."},
    {"ticker": "EOSE", "name": "Eos Energy Enterprises, Inc."},
    {"ticker": "EPAC", "name": "Enerpac Tool Group Corp"},
    {"ticker": "EPC", "name": "EDGEWELL PERSONAL CARE Co"},
    {"ticker": "EPM", "name": "Evolution Petroleum Corp"},
    {"ticker": "EPRT", "name": "Essential Properties Realty Trust, Inc."},
    {"ticker": "EPSN", "name": "Epsilon Energy Ltd."},
    {"ticker": "EQBK", "name": "Equity Bancshares Inc"},
    {"ticker": "ERAS", "name": "Erasca, Inc."},
    {"ticker": "ERII", "name": "Energy Recovery, Inc."},
    {"ticker": "EROC", "name": "ERock, Inc."},
    {"ticker": "ESCA", "name": "Escalade Inc"},
    {"ticker": "ESE", "name": "Esco Technologies Inc"},
    {"ticker": "ESNT", "name": "Essent Group Ltd."},
    {"ticker": "ESOA", "name": "Energy Services of America CORP"},
    {"ticker": "ESP", "name": "Espey Mfg & Electronics Corp"},
    {"ticker": "ESQ", "name": "Esquire Financial Holdings, Inc."},
    {"ticker": "ESRT", "name": "Empire State Realty Trust, Inc."},
    {"ticker": "ESTA", "name": "Establishment Labs Holdings Inc."},
    {"ticker": "ETD", "name": "Ethan Allen Interiors Inc"},
    {"ticker": "ETON", "name": "Eton Pharmaceuticals, Inc."},
    {"ticker": "EU", "name": "enCore Energy Corp."},
    {"ticker": "EVC", "name": "Entravision Communications Corp"},
    {"ticker": "EVCM", "name": "EverCommerce Inc."},
    {"ticker": "EVER", "name": "EverQuote, Inc."},
    {"ticker": "EVEX", "name": "Eve Holding, Inc."},
    {"ticker": "EVGO", "name": "EVgo Inc."},
    {"ticker": "EVH", "name": "Evolent Health, Inc."},
    {"ticker": "EVI", "name": "Evi Industries, Inc."},
    {"ticker": "EVLV", "name": "Evolv Technologies Holdings, Inc."},
    {"ticker": "EVMN", "name": "Evommune, Inc."},
    {"ticker": "EVTC", "name": "EVERTEC, Inc."},
    {"ticker": "EWTX", "name": "Edgewise Therapeutics, Inc."},
    {"ticker": "EXPO", "name": "Exponent Inc"},
    {"ticker": "EXTR", "name": "Extreme Networks Inc"},
    {"ticker": "EYE", "name": "National Vision Holdings, Inc."},
    {"ticker": "EYPT", "name": "EyePoint, Inc."},
    {"ticker": "FA", "name": "First Advantage Corp"},
    {"ticker": "FBIZ", "name": "First Business Financial Services, Inc."},
    {"ticker": "FBK", "name": "FB Financial Corp"},
    {"ticker": "FBLA", "name": "FB Bancorp, Inc."},
    {"ticker": "FBNC", "name": "First Bancorp"},
    {"ticker": "FBP", "name": "First Bancorp"},
    {"ticker": "FBRT", "name": "Franklin BSP Realty Trust, Inc."},
    {"ticker": "FBYD", "name": "Falcon's Beyond Global, Inc."},
    {"ticker": "FC", "name": "Franklin Covey Co"},
    {"ticker": "FCAP", "name": "First Capital Inc"},
    {"ticker": "FCBC", "name": "First Community Bankshares Inc"},
    {"ticker": "FCBM", "name": "First Carolina Financial Services, Inc."},
    {"ticker": "FCCO", "name": "First Community Corp"},
    {"ticker": "FCEL", "name": "Fuelcell Energy Inc"},
    {"ticker": "FCF", "name": "First Commonwealth Financial Corp"},
    {"ticker": "FCFS", "name": "FirstCash Holdings, Inc."},
    {"ticker": "FCPT", "name": "Four Corners Property Trust, Inc."},
    {"ticker": "FDBC", "name": "Fidelity D & D Bancorp Inc"},
    {"ticker": "FDMT", "name": "4D Molecular Therapeutics, Inc."},
    {"ticker": "FEIM", "name": "Frequency Electronics Inc"},
    {"ticker": "FELE", "name": "Franklin Electric Co Inc"},
    {"ticker": "FENC", "name": "Fennec Pharmaceuticals Inc."},
    {"ticker": "FET", "name": "Forum Energy Technologies, Inc."},
    {"ticker": "FF", "name": "FutureFuel Corp."},
    {"ticker": "FFBC", "name": "First Financial Bancorp"},
    {"ticker": "FFIN", "name": "First Financial Bankshares Inc"},
    {"ticker": "FG", "name": "F&G Annuities & Life, Inc."},
    {"ticker": "FGBI", "name": "First Guaranty Bancshares, Inc."},
    {"ticker": "FHTX", "name": "Foghorn Therapeutics Inc."},
    {"ticker": "FIBK", "name": "First Interstate Bancsystem Inc"},
    {"ticker": "FIGS", "name": "FIGS, Inc."},
    {"ticker": "FINW", "name": "Finwise Bancorp"},
    {"ticker": "FIP", "name": "FTAI Infrastructure Inc."},
    {"ticker": "FISI", "name": "Financial Institutions Inc"},
    {"ticker": "FIVN", "name": "Five9, Inc."},
    {"ticker": "FIZZ", "name": "National Beverage Corp"},
    {"ticker": "FJET", "name": "Starfighters Space, Inc."},
    {"ticker": "FLG", "name": "Flagstar Bank, National Association"},
    {"ticker": "FLGT", "name": "Fulgent Genetics, Inc."},
    {"ticker": "FLNC", "name": "Fluence Energy, Inc."},
    {"ticker": "FLNG", "name": "Flex LNG Ltd."},
    {"ticker": "FLO", "name": "Flowers Foods Inc"},
    {"ticker": "FLOC", "name": "Flowco Holdings Inc."},
    {"ticker": "FLR", "name": "Fluor Corp"},
    {"ticker": "FLWS", "name": "1 800 Flowers Com Inc"},
    {"ticker": "FLXS", "name": "Flexsteel Industries Inc"},
    {"ticker": "FLY", "name": "Firefly Aerospace Inc."},
    {"ticker": "FLYW", "name": "Flywire Corp"},
    {"ticker": "FLYX", "name": "Flyexclusive Inc."},
    {"ticker": "FMAO", "name": "Farmers & Merchants Bancorp Inc"},
    {"ticker": "FMBH", "name": "First Mid Bancshares, Inc."},
    {"ticker": "FMC", "name": "Fmc Corp"},
    {"ticker": "FMNB", "name": "Farmers National Banc Corp"},
    {"ticker": "FNKO", "name": "Funko, Inc."},
    {"ticker": "FNLC", "name": "First Bancorp, Inc"},
    {"ticker": "FNRN", "name": "First Northern Community Bancorp"},
    {"ticker": "FOA", "name": "Finance of America Companies Inc."},
    {"ticker": "FOR", "name": "Forestar Group Inc."},
    {"ticker": "FOSL", "name": "Fossil Group, Inc."},
    {"ticker": "FOXF", "name": "Fox Factory Holding Corp"},
    {"ticker": "FPI", "name": "Farmland Partners Inc."},
    {"ticker": "FRAF", "name": "Franklin Financial Services Corp"},
    {"ticker": "FRBA", "name": "FIRST BANK"},
    {"ticker": "FRD", "name": "Friedman Industries Inc"},
    {"ticker": "FRME", "name": "First Merchants Corp"},
    {"ticker": "FROG", "name": "JFrog Ltd"},
    {"ticker": "FRPH", "name": "Frp Holdings, Inc."},
    {"ticker": "FRSH", "name": "Freshworks Inc."},
    {"ticker": "FRST", "name": "Primis Financial Corp."},
    {"ticker": "FSBC", "name": "Five Star Bancorp"},
    {"ticker": "FSBW", "name": "FS Bancorp, Inc."},
    {"ticker": "FSLY", "name": "Fastly, Inc."},
    {"ticker": "FSS", "name": "Federal Signal Corp"},
    {"ticker": "FSTR", "name": "Foster L B Co"},
    {"ticker": "FSUN", "name": "Firstsun Capital Bancorp"},
    {"ticker": "FTDR", "name": "Frontdoor, Inc."},
    {"ticker": "FTK", "name": "Flotek Industries Inc"},
    {"ticker": "FTRE", "name": "Fortrea Holdings Inc."},
    {"ticker": "FUBO", "name": "FuboTV Inc."},
    {"ticker": "FUL", "name": "Fuller H B Co"},
    {"ticker": "FULC", "name": "Fulcrum Therapeutics, Inc."},
    {"ticker": "FULT", "name": "Fulton Financial Corp"},
    {"ticker": "FUN", "name": "Six Flags Entertainment Corporation"},
    {"ticker": "FUNC", "name": "First United Corp"},
    {"ticker": "FVCB", "name": "FVCBankcorp, Inc."},
    {"ticker": "FVR", "name": "FrontView REIT, Inc."},
    {"ticker": "FWDI", "name": "Forward Industries, Inc."},
    {"ticker": "FWRD", "name": "Forward Air Corp"},
    {"ticker": "FWRG", "name": "First Watch Restaurant Group, Inc."},
    {"ticker": "FXNC", "name": "First National Corp"},
    {"ticker": "GABC", "name": "German American Bancorp, Inc."},
    {"ticker": "GALT", "name": "Galectin Therapeutics Inc"},
    {"ticker": "GATX", "name": "Gatx Corp"},
    {"ticker": "GBCI", "name": "Glacier Bancorp, Inc."},
    {"ticker": "GBFH", "name": "GBank Financial Holdings Inc."},
    {"ticker": "GBX", "name": "Greenbrier Companies Inc"},
    {"ticker": "GCBC", "name": "Greene Bancorp, Inc."},
    {"ticker": "GCMG", "name": "GCM Grosvenor Inc."},
    {"ticker": "GCO", "name": "Genesco Inc"},
    {"ticker": "GCT", "name": "GigaCloud Technology Inc"},
    {"ticker": "GDOT", "name": "Green Dot Corp"},
    {"ticker": "GDYN", "name": "Grid Dynamics Holdings, Inc."},
    {"ticker": "GEF", "name": "Greif, Inc"},
    {"ticker": "GEF-B", "name": "Greif, Inc"},
    {"ticker": "GEMI", "name": "Gemini Space Station, Inc."},
    {"ticker": "GENB", "name": "Generate Biomedicines, Inc."},
    {"ticker": "GENC", "name": "Gencor Industries Inc"},
    {"ticker": "GENI", "name": "Genius Sports Ltd"},
    {"ticker": "GEO", "name": "Geo Group Inc"},
    {"ticker": "GERN", "name": "Geron Corp"},
    {"ticker": "GEVO", "name": "Gevo, Inc."},
    {"ticker": "GFF", "name": "Griffon Corp"},
    {"ticker": "GHC", "name": "Graham Holdings Co"},
    {"ticker": "GHM", "name": "Graham Corp"},
    {"ticker": "GIC", "name": "GLOBAL INDUSTRIAL Co"},
    {"ticker": "GIII", "name": "G III Apparel Group Ltd"},
    {"ticker": "GKOS", "name": "GLAUKOS Corp"},
    {"ticker": "GLIBA", "name": "Liberty Capital Corp"},
    {"ticker": "GLIBK", "name": "Liberty Capital Corp"},
    {"ticker": "GLNG", "name": "Golar Lng Ltd"},
    {"ticker": "GLOB", "name": "Globant S.A."},
    {"ticker": "GLRE", "name": "Greenlight Capital Re, Ltd."},
    {"ticker": "GLSI", "name": "Greenwich LifeSciences, Inc."},
    {"ticker": "GLUE", "name": "Monte Rosa Therapeutics, Inc."},
    {"ticker": "GMRS", "name": "GMR Solutions Inc."},
    {"ticker": "GNE", "name": "Genie Energy Ltd."},
    {"ticker": "GNK", "name": "Genco Shipping & Trading Ltd"},
    {"ticker": "GNL", "name": "Global Net Lease, Inc."},
    {"ticker": "GNW", "name": "Genworth Financial Inc"},
    {"ticker": "GO", "name": "Grocery Outlet Holding Corp."},
    {"ticker": "GOGO", "name": "Gogo Inc."},
    {"ticker": "GOLD", "name": "Gold.com, Inc."},
    {"ticker": "GOLF", "name": "Acushnet Holdings Corp."},
    {"ticker": "GOOD", "name": "Gladstone Commercial Corp"},
    {"ticker": "GPGI", "name": "GPGI, Inc."},
    {"ticker": "GPI", "name": "Group 1 Automotive Inc"},
    {"ticker": "GPOR", "name": "Gulfport Energy Corp"},
    {"ticker": "GPRE", "name": "Green Plains Inc."},
    {"ticker": "GPRO", "name": "GoPro, Inc."},
    {"ticker": "GRAL", "name": "GRAIL, Inc."},
    {"ticker": "GRBK", "name": "Green Brick Partners, Inc."},
    {"ticker": "GRC", "name": "Gorman Rupp Co"},
    {"ticker": "GRDN", "name": "Guardian Pharmacy Services, Inc."},
    {"ticker": "GRND", "name": "Grindr Inc."},
    {"ticker": "GRNT", "name": "Granite Ridge Resources, Inc."},
    {"ticker": "GRPN", "name": "Groupon, Inc."},
    {"ticker": "GSBC", "name": "Great Southern Bancorp, Inc."},
    {"ticker": "GSHD", "name": "Goosehead Insurance, Inc."},
    {"ticker": "GSIT", "name": "Gsi Technology Inc"},
    {"ticker": "GSM", "name": "Ferroglobe PLC"},
    {"ticker": "GT", "name": "Goodyear Tire & Rubber Co"},
    {"ticker": "GTM", "name": "ZoomInfo Technologies Inc."},
    {"ticker": "GTN", "name": "Gray Media, Inc"},
    {"ticker": "GTX", "name": "Garrett Motion Inc."},
    {"ticker": "GTY", "name": "Getty Realty Corp"},
    {"ticker": "GVA", "name": "Granite Construction Inc"},
    {"ticker": "GWRS", "name": "Global Water Resources, Inc."},
    {"ticker": "GYRE", "name": "Gyre Therapeutics, Inc."},
    {"ticker": "HAE", "name": "Haemonetics Corp"},
    {"ticker": "HAFC", "name": "Hanmi Financial Corp"},
    {"ticker": "HAPN", "name": "Happen, Inc."},
    {"ticker": "HASI", "name": "HA Sustainable Infrastructure Capital, Inc."},
    {"ticker": "HAWK", "name": "HawkEye 360, Inc."},
    {"ticker": "HBB", "name": "Hamilton Beach Brands Holding Co"},
    {"ticker": "HBCP", "name": "Home Bancorp, Inc."},
    {"ticker": "HBNC", "name": "Horizon Bancorp Inc"},
    {"ticker": "HBT", "name": "HBT Financial, Inc."},
    {"ticker": "HCC", "name": "Warrior Met Coal, Inc."},
    {"ticker": "HCI", "name": "HCI Group, Inc."},
    {"ticker": "HCKT", "name": "Hackett Group, Inc."},
    {"ticker": "HCSG", "name": "Healthcare Services Group Inc"},
    {"ticker": "HDSN", "name": "Hudson Technologies Inc"},
    {"ticker": "HE", "name": "Hawaiian Electric Industries Inc"},
    {"ticker": "HELE", "name": "Helen Of Troy Ltd"},
    {"ticker": "HFWA", "name": "Heritage Financial Corp"},
    {"ticker": "HG", "name": "Hamilton Insurance Group, Ltd."},
    {"ticker": "HGV", "name": "Hilton Grand Vacations Inc."},
    {"ticker": "HIFS", "name": "HINGHAM INSTITUTION FOR SAVINGS"},
    {"ticker": "HIMS", "name": "Hims & Hers Health, Inc."},
    {"ticker": "HIPO", "name": "Hippo Holdings Inc."},
    {"ticker": "HIW", "name": "Highwoods Properties, Inc."},
    {"ticker": "HLF", "name": "Herbalife Ltd."},
    {"ticker": "HLIO", "name": "Helios Technologies, Inc."},
    {"ticker": "HLIT", "name": "Harmonic Inc."},
    {"ticker": "HLLY", "name": "Holley Inc."},
    {"ticker": "HLMN", "name": "Hillman Solutions Corp."},
    {"ticker": "HMH", "name": "HMH Holding Inc"},
    {"ticker": "HMN", "name": "Horace Mann Educators Corp"},
    {"ticker": "HNGE", "name": "Hinge Health, Inc."},
    {"ticker": "HNI", "name": "Hni Corp"},
    {"ticker": "HNRG", "name": "Hallador Energy Co"},
    {"ticker": "HNST", "name": "Honest Company, Inc."},
    {"ticker": "HNVR", "name": "Hanover Bancorp, Inc."},
    {"ticker": "HOG", "name": "Harley-Davidson, Inc."},
    {"ticker": "HOMB", "name": "Home Bancshares Inc"},
    {"ticker": "HOPE", "name": "Hope Bancorp Inc"},
    {"ticker": "HOS", "name": "Hornbeck Offshore Services, Inc."},
    {"ticker": "HOV", "name": "Hovnanian Enterprises Inc"},
    {"ticker": "HP", "name": "Helmerich & Payne, Inc."},
    {"ticker": "HPK", "name": "HighPeak Energy, Inc."},
    {"ticker": "HPP", "name": "Hudson Pacific Properties, Inc."},
    {"ticker": "HQI", "name": "HireQuest, Inc."},
    {"ticker": "HQY", "name": "Healthequity, Inc."},
    {"ticker": "HRI", "name": "Herc Holdings Inc"},
    {"ticker": "HRMY", "name": "Harmony Biosciences Holdings, Inc."},
    {"ticker": "HROW", "name": "Harrow, Inc."},
    {"ticker": "HRTG", "name": "Heritage Insurance Holdings, Inc."},
    {"ticker": "HRTX", "name": "Heron Therapeutics, Inc."},
    {"ticker": "HSHP", "name": "Himalaya Shipping Ltd."},
    {"ticker": "HSTM", "name": "Healthstream Inc"},
    {"ticker": "HTB", "name": "HomeTrust Bancshares, Inc."},
    {"ticker": "HTFL", "name": "Heartflow, Inc."},
    {"ticker": "HTH", "name": "Hilltop Holdings Inc."},
    {"ticker": "HTLD", "name": "Heartland Express Inc"},
    {"ticker": "HTO", "name": "H2o America"},
    {"ticker": "HTZ", "name": "Hertz Global Holdings, Inc"},
    {"ticker": "HUBG", "name": "Hub Group, Inc."},
    {"ticker": "HUCK", "name": "Huckleberry.ai, Inc."},
    {"ticker": "HUN", "name": "Huntsman CORP"},
    {"ticker": "HURN", "name": "Huron Consulting Group Inc."},
    {"ticker": "HUT", "name": "Hut 8 Corp."},
    {"ticker": "HVT", "name": "Haverty Furniture Companies Inc"},
    {"ticker": "HWBK", "name": "Hawthorn Bancshares, Inc."},
    {"ticker": "HWC", "name": "Hancock Whitney Corp"},
    {"ticker": "HWKN", "name": "Hawkins Inc"},
    {"ticker": "HY", "name": "Hyster-Yale, Inc."},
    {"ticker": "HYLN", "name": "Hyliion Holdings Corp."},
    {"ticker": "HYMC", "name": "Hycroft Mining Holding Corp"},
    {"ticker": "HYPR", "name": "Hyperfine, Inc."},
    {"ticker": "HZO", "name": "Marinemax Inc"},
    {"ticker": "IA", "name": "Innovative Solutions & Support Inc"},
    {"ticker": "IART", "name": "Integra Lifesciences Holdings Corp"},
    {"ticker": "IBCP", "name": "Independent Bank Corp"},
    {"ticker": "IBEX", "name": "IBEX Ltd"},
    {"ticker": "IBOC", "name": "International Bancshares Corp"},
    {"ticker": "IBP", "name": "Installed Building Products, Inc."},
    {"ticker": "IBRX", "name": "ImmunityBio, Inc."},
    {"ticker": "IBTA", "name": "Ibotta, Inc."},
    {"ticker": "ICFI", "name": "ICF International, Inc."},
    {"ticker": "ICHR", "name": "Ichor Holdings, Ltd."},
    {"ticker": "ICUI", "name": "Icu Medical Inc"},
    {"ticker": "IDCC", "name": "InterDigital, Inc."},
    {"ticker": "IDN", "name": "Intellicheck, Inc."},
    {"ticker": "IDR", "name": "Idaho Strategic Resources, Inc."},
    {"ticker": "IDT", "name": "Idt Corp"},
    {"ticker": "IDYA", "name": "IDEAYA Biosciences, Inc."},
    {"ticker": "IE", "name": "Ivanhoe Electric Inc."},
    {"ticker": "IHRT", "name": "iHeartMedia, Inc."},
    {"ticker": "III", "name": "Information Services Group Inc."},
    {"ticker": "IIIN", "name": "Insteel Industries Inc"},
    {"ticker": "IIIV", "name": "i3 Verticals, Inc."},
    {"ticker": "IIPR", "name": "Innovative Industrial Properties Inc"},
    {"ticker": "IKT", "name": "Inhibikase Therapeutics, Inc."},
    {"ticker": "ILPT", "name": "Industrial Logistics Properties Trust"},
    {"ticker": "IMAX", "name": "Imax Corp"},
    {"ticker": "IMKTA", "name": "Ingles Markets Inc"},
    {"ticker": "IMMR", "name": "Immersion Corp"},
    {"ticker": "IMMX", "name": "Immix Biopharma, Inc."},
    {"ticker": "IMNM", "name": "Immunome Inc."},
    {"ticker": "IMRX", "name": "Immuneering Corp"},
    {"ticker": "IMVT", "name": "Immunovant, Inc."},
    {"ticker": "IMXI", "name": "International Money Express, Inc."},
    {"ticker": "INBK", "name": "First Internet Bancorp"},
    {"ticker": "INBX", "name": "Inhibrx Biosciences, Inc."},
    {"ticker": "INDB", "name": "Independent Bank Corp"},
    {"ticker": "INDI", "name": "indie Semiconductor, Inc."},
    {"ticker": "INFQ", "name": "Infleqtion, Inc."},
    {"ticker": "INFU", "name": "InfuSystem Holdings, Inc"},
    {"ticker": "INGN", "name": "Inogen Inc"},
    {"ticker": "INN", "name": "Summit Hotel Properties, Inc."},
    {"ticker": "INNV", "name": "InnovAge Holding Corp."},
    {"ticker": "INOD", "name": "Innodata Inc"},
    {"ticker": "INR", "name": "Infinity Natural Resources, Inc."},
    {"ticker": "INSE", "name": "Inspired Entertainment, Inc."},
    {"ticker": "INSG", "name": "Inseego Corp."},
    {"ticker": "INSP", "name": "Inspire Medical Systems, Inc."},
    {"ticker": "INSW", "name": "International Seaways, Inc."},
    {"ticker": "INTA", "name": "Intapp, Inc."},
    {"ticker": "INTT", "name": "Intest Corp"},
    {"ticker": "INV", "name": "Innventure, Inc."},
    {"ticker": "INVA", "name": "Innoviva, Inc."},
    {"ticker": "INVX", "name": "Innovex International, Inc."},
    {"ticker": "IOSP", "name": "Innospec Inc."},
    {"ticker": "IOVA", "name": "Iovance Biotherapeutics, Inc."},
    {"ticker": "IPAR", "name": "Interparfums Inc"},
    {"ticker": "IPI", "name": "Intrepid Potash, Inc."},
    {"ticker": "IPSC", "name": "Century Therapeutics, Inc."},
    {"ticker": "IRD", "name": "Opus Genetics, Inc."},
    {"ticker": "IRMD", "name": "Iradimed Corp"},
    {"ticker": "IRON", "name": "Disc Medicine, Inc."},
    {"ticker": "IRT", "name": "Independence Realty Trust, Inc."},
    {"ticker": "IRTC", "name": "iRhythm Holdings, Inc."},
    {"ticker": "IRWD", "name": "Ironwood Pharmaceuticals Inc"},
    {"ticker": "ISBA", "name": "Isabella Bank Corp"},
    {"ticker": "ISTR", "name": "Investar Holding Corp"},
    {"ticker": "ITG", "name": "ITG, Inc."},
    {"ticker": "ITGR", "name": "Integer Holdings Corp"},
    {"ticker": "ITIC", "name": "Investors Title Co"},
    {"ticker": "ITRI", "name": "Itron, Inc."},
    {"ticker": "IVR", "name": "Invesco Mortgage Capital Inc."},
    {"ticker": "IVT", "name": "InvenTrust Properties Corp."},
    {"ticker": "IVVD", "name": "Invivyd, Inc."},
    {"ticker": "JACK", "name": "Jack In The Box Inc"},
    {"ticker": "JAKK", "name": "Jakks Pacific Inc"},
    {"ticker": "JANX", "name": "Janux Therapeutics, Inc."},
    {"ticker": "JBGS", "name": "JBG SMITH Properties"},
    {"ticker": "JBI", "name": "Janus International Group, Inc."},
    {"ticker": "JBIO", "name": "Jade Biosciences, Inc."},
    {"ticker": "JBLU", "name": "Jetblue Airways Corp"},
    {"ticker": "JBSS", "name": "Sanfilippo John B & Son Inc"},
    {"ticker": "JBTM", "name": "JBT MAREL Corp"},
    {"ticker": "JCAP", "name": "Jefferson Capital, Inc."},
    {"ticker": "JILL", "name": "J.Jill, Inc."},
    {"ticker": "JJSF", "name": "J&J Snack Foods Corp"},
    {"ticker": "JMSB", "name": "John Marshall Bancorp, Inc."},
    {"ticker": "JOBY", "name": "Joby Aviation, Inc."},
    {"ticker": "JOE", "name": "ST JOE Co"},
    {"ticker": "JOUT", "name": "Johnson Outdoors Inc"},
    {"ticker": "JRVR", "name": "James River Group Holdings, Inc."},
    {"ticker": "JXN", "name": "Jackson Financial Inc."},
    {"ticker": "KAI", "name": "Kadant Inc"},
    {"ticker": "KALU", "name": "Kaiser Aluminum Corp"},
    {"ticker": "KARD", "name": "Kardigan, Inc."},
    {"ticker": "KBH", "name": "Kb Home"},
    {"ticker": "KE", "name": "Kimball Electronics, Inc."},
    {"ticker": "KEEL", "name": "Keel Infrastructure Corp."},
    {"ticker": "KELYA", "name": "Kelly Services Inc"},
    {"ticker": "KFRC", "name": "Kforce Inc"},
    {"ticker": "KFY", "name": "Korn Ferry"},
    {"ticker": "KGEI", "name": "Kolibri Global Energy Inc."},
    {"ticker": "KGS", "name": "Kodiak Gas Services, Inc."},
    {"ticker": "KIDS", "name": "Orthopediatrics Corp"},
    {"ticker": "KINS", "name": "Kingstone Companies, Inc."},
    {"ticker": "KLC", "name": "KinderCare Learning Companies, Inc."},
    {"ticker": "KLIC", "name": "Kulicke & Soffa Industries Inc"},
    {"ticker": "KLRA", "name": "Kailera Therapeutics, Inc."},
    {"ticker": "KLTR", "name": "Kaltura Inc"},
    {"ticker": "KMPR", "name": "KEMPER Corp"},
    {"ticker": "KMT", "name": "Kennametal Inc"},
    {"ticker": "KMTS", "name": "Kestra Medical Technologies, Ltd."},
    {"ticker": "KN", "name": "Knowles Corp"},
    {"ticker": "KNF", "name": "Knife River Corp"},
    {"ticker": "KNSA", "name": "Kiniksa Pharmaceuticals International, plc"},
    {"ticker": "KNTK", "name": "Kinetik Holdings Inc."},
    {"ticker": "KOD", "name": "Kodiak Sciences Inc."},
    {"ticker": "KODK", "name": "Eastman Kodak Co"},
    {"ticker": "KOP", "name": "Koppers Holdings Inc."},
    {"ticker": "KOPN", "name": "Kopin Corp"},
    {"ticker": "KOS", "name": "Kosmos Energy Ltd."},
    {"ticker": "KREF", "name": "KKR Real Estate Finance Trust Inc."},
    {"ticker": "KRG", "name": "Kite Realty Group Trust"},
    {"ticker": "KRMD", "name": "KORU Medical Systems, Inc."},
    {"ticker": "KRNY", "name": "Kearny Financial Corp."},
    {"ticker": "KRO", "name": "Kronos Worldwide Inc"},
    {"ticker": "KROS", "name": "Keros Therapeutics, Inc."},
    {"ticker": "KRRO", "name": "Korro Bio, Inc."},
    {"ticker": "KRT", "name": "Karat Packaging Inc."},
    {"ticker": "KRUS", "name": "Kura Sushi USA, Inc."},
    {"ticker": "KRYS", "name": "Krystal Biotech, Inc."},
    {"ticker": "KSS", "name": "KOHLS Corp"},
    {"ticker": "KTB", "name": "Kontoor Brands, Inc."},
    {"ticker": "KURA", "name": "Kura Oncology, Inc."},
    {"ticker": "KVHI", "name": "Kvh Industries Inc De"},
    {"ticker": "KWR", "name": "Quaker Chemical Corp"},
    {"ticker": "KWY", "name": "KINGSWAY Corp"},
    {"ticker": "KYMR", "name": "Kymera Therapeutics, Inc."},
    {"ticker": "KYTX", "name": "Kyverna Therapeutics, Inc."},
    {"ticker": "LADR", "name": "Ladder Capital Corp"},
    {"ticker": "LAND", "name": "GLADSTONE LAND Corp"},
    {"ticker": "LARK", "name": "Landmark Bancorp Inc"},
    {"ticker": "LASR", "name": "Nlight, Inc."},
    {"ticker": "LAUR", "name": "Laureate Education, Inc."},
    {"ticker": "LAW", "name": "CS Disco, Inc."},
    {"ticker": "LBRT", "name": "Liberty Energy Inc."},
    {"ticker": "LBRX", "name": "Lb Pharmaceuticals Inc"},
    {"ticker": "LCID", "name": "Lucid Group, Inc."},
    {"ticker": "LCII", "name": "Lci Industries"},
    {"ticker": "LCLN", "name": "Lincoln International, Inc."},
    {"ticker": "LCNB", "name": "Lcnb Corp"},
    {"ticker": "LCTX", "name": "Lineage Cell Therapeutics, Inc."},
    {"ticker": "LCUT", "name": "Lifetime Brands, Inc"},
    {"ticker": "LDI", "name": "loanDepot, Inc."},
    {"ticker": "LE", "name": "Lands' End, Inc."},
    {"ticker": "LEE", "name": "LEE ENTERPRISES, Inc"},
    {"ticker": "LEGH", "name": "Legacy Housing Corp"},
    {"ticker": "LENZ", "name": "LENZ Therapeutics, Inc."},
    {"ticker": "LEU", "name": "Centrus Energy Corp"},
    {"ticker": "LFCR", "name": "Lifecore Biomedical, Inc. \\De\\"},
    {"ticker": "LFMD", "name": "LifeMD, Inc."},
    {"ticker": "LFST", "name": "LifeStance Health Group, Inc."},
    {"ticker": "LFTO", "name": "Liftoff Mobile, Inc."},
    {"ticker": "LGIH", "name": "LGI Homes, Inc."},
    {"ticker": "LGN", "name": "Legence Corp."},
    {"ticker": "LGND", "name": "Ligand Pharmaceuticals Inc"},
    {"ticker": "LIF", "name": "Life360, Inc."},
    {"ticker": "LILA", "name": "Liberty Latin America Ltd."},
    {"ticker": "LILAK", "name": "Liberty Latin America Ltd."},
    {"ticker": "LIME", "name": "Neutron Holdings, Inc."},
    {"ticker": "LINC", "name": "Lincoln Educational Services Corp"},
    {"ticker": "LIND", "name": "Lindblad Expeditions Holdings, Inc."},
    {"ticker": "LION", "name": "Lionsgate Studios Corp."},
    {"ticker": "LIVN", "name": "LivaNova PLC"},
    {"ticker": "LKFN", "name": "Lakeland Financial Corp"},
    {"ticker": "LMAT", "name": "Lemaitre Vascular Inc"},
    {"ticker": "LMB", "name": "Limbach Holdings, Inc."},
    {"ticker": "LMND", "name": "Lemonade, Inc."},
    {"ticker": "LMNR", "name": "Limoneira CO"},
    {"ticker": "LMRI", "name": "Lumexa Imaging Holdings, Inc."},
    {"ticker": "LNN", "name": "Lindsay Corp"},
    {"ticker": "LNTH", "name": "Lantheus Holdings, Inc."},
    {"ticker": "LOB", "name": "Live Oak Bancshares, Inc."},
    {"ticker": "LOCO", "name": "El Pollo Loco Holdings, Inc."},
    {"ticker": "LODE", "name": "Comstock Inc."},
    {"ticker": "LOVE", "name": "Lovesac Co"},
    {"ticker": "LPG", "name": "Dorian Lpg Ltd."},
    {"ticker": "LPTH", "name": "Lightpath Technologies Inc"},
    {"ticker": "LQDA", "name": "Liquidia Corp"},
    {"ticker": "LQDT", "name": "Liquidity Services Inc"},
    {"ticker": "LRMR", "name": "Larimar Therapeutics, Inc."},
    {"ticker": "LRN", "name": "Stride, Inc."},
    {"ticker": "LTBR", "name": "LIGHTBRIDGE Corp"},
    {"ticker": "LTC", "name": "Ltc Properties Inc"},
    {"ticker": "LTH", "name": "Life Time Group Holdings, Inc."},
    {"ticker": "LTRX", "name": "Lantronix Inc"},
    {"ticker": "LUCD", "name": "Lucid Diagnostics Inc."},
    {"ticker": "LUMN", "name": "Lumen Technologies, Inc."},
    {"ticker": "LUNR", "name": "Intuitive Machines, Inc."},
    {"ticker": "LVWR", "name": "LiveWire Group, Inc."},
    {"ticker": "LWAY", "name": "Lifeway Foods, Inc."},
    {"ticker": "LWLG", "name": "Lightwave Logic, Inc."},
    {"ticker": "LXEO", "name": "Lexeo Therapeutics, Inc."},
    {"ticker": "LXFR", "name": "Luxfer Holdings PLC"},
    {"ticker": "LXRX", "name": "Lexicon Pharmaceuticals, Inc."},
    {"ticker": "LXU", "name": "Lsb Industries, Inc."},
    {"ticker": "LYEL", "name": "Lyell Immunopharma, Inc."},
    {"ticker": "LYTS", "name": "Lsi Industries Inc"},
    {"ticker": "LZ", "name": "Legalzoom.Com, Inc."},
    {"ticker": "LZB", "name": "La-Z-Boy Inc"},
    {"ticker": "LZM", "name": "Lifezone Metals Ltd"},
    {"ticker": "MAC", "name": "Macerich Co"},
    {"ticker": "MAGN", "name": "Magnera Corp"},
    {"ticker": "MAMA", "name": "Mama's Creations, Inc."},
    {"ticker": "MAN", "name": "ManpowerGroup Inc."},
    {"ticker": "MANE", "name": "Veradermics, Inc"},
    {"ticker": "MARA", "name": "MARA Holdings, Inc."},
    {"ticker": "MASS", "name": "908 Devices Inc."},
    {"ticker": "MATV", "name": "Mativ Holdings, Inc."},
    {"ticker": "MATW", "name": "Matthews International Corp"},
    {"ticker": "MATX", "name": "Matson, Inc."},
    {"ticker": "MAX", "name": "MediaAlpha, Inc."},
    {"ticker": "MAZE", "name": "Maze Therapeutics, Inc."},
    {"ticker": "MBC", "name": "MasterBrand, Inc."},
    {"ticker": "MBI", "name": "Mbia Inc"},
    {"ticker": "MBIN", "name": "Merchants Bancorp"},
    {"ticker": "MBUU", "name": "Malibu Boats, Inc."},
    {"ticker": "MBWM", "name": "Mercantile Bank Corp"},
    {"ticker": "MBX", "name": "MBX Biosciences, Inc."},
    {"ticker": "MC", "name": "Moelis & Co"},
    {"ticker": "MCB", "name": "Metropolitan Bank Holding Corp."},
    {"ticker": "MCBS", "name": "MetroCity Bankshares, Inc."},
    {"ticker": "MCFT", "name": "MasterCraft Boat Holdings, Inc."},
    {"ticker": "MCHB", "name": "Mechanics Bancorp"},
    {"ticker": "MCRI", "name": "Monarch Casino & Resort Inc"},
    {"ticker": "MCS", "name": "Marcus Corp"},
    {"ticker": "MCY", "name": "Mercury General Corp"},
    {"ticker": "MD", "name": "Pediatrix Medical Group, Inc."},
    {"ticker": "MDWD", "name": "MediWound Ltd."},
    {"ticker": "MDXG", "name": "Mimedx Group, Inc."},
    {"ticker": "MEC", "name": "Mayville Engineering Company, Inc."},
    {"ticker": "MEI", "name": "Methode Electronics Inc"},
    {"ticker": "METC", "name": "Ramaco Resources, Inc."},
    {"ticker": "METCB", "name": "Ramaco Resources, Inc."},
    {"ticker": "MFA", "name": "Mfa Financial, Inc."},
    {"ticker": "MFIN", "name": "Medallion Financial Corp"},
    {"ticker": "MG", "name": "Mistras Group, Inc."},
    {"ticker": "MGEE", "name": "Mge Energy Inc"},
    {"ticker": "MGNI", "name": "Magnite, Inc."},
    {"ticker": "MGNX", "name": "Macrogenics Inc"},
    {"ticker": "MGRC", "name": "Mcgrath Rentcorp"},
    {"ticker": "MGTX", "name": "MeiraGTx Holdings plc"},
    {"ticker": "MGY", "name": "Magnolia Oil & Gas Corp"},
    {"ticker": "MH", "name": "McGraw Hill, Inc."},
    {"ticker": "MHO", "name": "M/I Homes, Inc."},
    {"ticker": "MIAX", "name": "Miami International Holdings, Inc."},
    {"ticker": "MIR", "name": "Mirion Technologies, Inc."},
    {"ticker": "MIRM", "name": "Mirum Pharmaceuticals, Inc."},
    {"ticker": "MITK", "name": "Mitek Systems Inc"},
    {"ticker": "MITT", "name": "TPG Mortgage Investment Trust, Inc."},
    {"ticker": "MKTW", "name": "Marketwise, Inc."},
    {"ticker": "MLAB", "name": "Mesa Laboratories Inc"},
    {"ticker": "MLKN", "name": "Millerknoll, Inc."},
    {"ticker": "MLP", "name": "Maui Land & Pineapple Co Inc"},
    {"ticker": "MLR", "name": "Miller Industries Inc"},
    {"ticker": "MLYS", "name": "Mineralys Therapeutics, Inc."},
    {"ticker": "MMED", "name": "MiniMed Group, Inc."},
    {"ticker": "MMI", "name": "Marcus & Millichap, Inc."},
    {"ticker": "MMS", "name": "Maximus, Inc."},
    {"ticker": "MMSI", "name": "Merit Medical Systems Inc"},
    {"ticker": "MNKD", "name": "Mannkind Corp"},
    {"ticker": "MNPR", "name": "Monopar Therapeutics"},
    {"ticker": "MNRO", "name": "Monro, Inc."},
    {"ticker": "MNSB", "name": "MainStreet Bancshares, Inc."},
    {"ticker": "MNTK", "name": "Montauk Renewables, Inc."},
    {"ticker": "MNTN", "name": "MNTN, Inc."},
    {"ticker": "MOBI", "name": "Mobia Medical, Inc."},
    {"ticker": "MOG-A", "name": "Moog Inc."},
    {"ticker": "MOV", "name": "Movado Group Inc"},
    {"ticker": "MPAA", "name": "Motorcar Parts Of America Inc"},
    {"ticker": "MPB", "name": "Mid Penn Bancorp Inc"},
    {"ticker": "MPLT", "name": "MapLight Therapeutics, Inc."},
    {"ticker": "MPTI", "name": "M-tron Industries, Inc."},
    {"ticker": "MQ", "name": "Marqeta, Inc."},
    {"ticker": "MRAM", "name": "Everspin Technologies Inc."},
    {"ticker": "MRBK", "name": "Meridian Corp"},
    {"ticker": "MRCY", "name": "Mercury Systems Inc"},
    {"ticker": "MRTN", "name": "Marten Transport Ltd"},
    {"ticker": "MRVI", "name": "Maravai Lifesciences Holdings, Inc."},
    {"ticker": "MRX", "name": "Marex Group Ltd"},
    {"ticker": "MSBI", "name": "Midland States Bancorp, Inc."},
    {"ticker": "MSEX", "name": "Middlesex Water Co"},
    {"ticker": "MSGE", "name": "Madison Square Garden Entertainment Corp."},
    {"ticker": "MTH", "name": "Meritage Homes CORP"},
    {"ticker": "MTRN", "name": "MATERION Corp"},
    {"ticker": "MTRX", "name": "Matrix Service Co"},
    {"ticker": "MTUS", "name": "Metallus Inc."},
    {"ticker": "MTW", "name": "Manitowoc Co Inc"},
    {"ticker": "MTX", "name": "Minerals Technologies Inc"},
    {"ticker": "MUR", "name": "Murphy Oil Corp"},
    {"ticker": "MUX", "name": "McEwen Inc."},
    {"ticker": "MVBF", "name": "Mvb Financial Corp"},
    {"ticker": "MVST", "name": "Microvast Holdings, Inc."},
    {"ticker": "MWA", "name": "Mueller Water Products, Inc."},
    {"ticker": "MXL", "name": "Maxlinear, Inc"},
    {"ticker": "MYE", "name": "Myers Industries Inc"},
    {"ticker": "MYFW", "name": "First Western Financial Inc"},
    {"ticker": "MYGN", "name": "Myriad Genetics Inc"},
    {"ticker": "MYRG", "name": "Myr Group Inc."},
    {"ticker": "MZTI", "name": "Marzetti Co"},
    {"ticker": "NABL", "name": "N-able, Inc."},
    {"ticker": "NAGE", "name": "Niagen Bioscience, Inc."},
    {"ticker": "NAT", "name": "NORDIC AMERICAN TANKERS Ltd"},
    {"ticker": "NATL", "name": "NCR Atleos Corp"},
    {"ticker": "NATR", "name": "Natures Sunshine Products Inc"},
    {"ticker": "NAUT", "name": "Nautilus Biotechnology, Inc."},
    {"ticker": "NAVI", "name": "Navient Holdings, Inc."},
    {"ticker": "NAVN", "name": "Navan, Inc."},
    {"ticker": "NB", "name": "Niocorp Developments Ltd"},
    {"ticker": "NBBK", "name": "NB Bancorp, Inc."},
    {"ticker": "NBHC", "name": "National Bank Holdings Corp"},
    {"ticker": "NBN", "name": "NORTHEAST BANK"},
    {"ticker": "NBR", "name": "Nabors Industries Ltd"},
    {"ticker": "NBTB", "name": "Nbt Bancorp Inc"},
    {"ticker": "NC", "name": "Nacco Industries Inc"},
    {"ticker": "NCMI", "name": "National CineMedia, Inc."},
    {"ticker": "NCNO", "name": "nCino, Inc."},
    {"ticker": "NE", "name": "Noble Corp plc"},
    {"ticker": "NECB", "name": "NorthEast Community Bancorp, Inc."},
    {"ticker": "NEO", "name": "Neogenomics Inc"},
    {"ticker": "NEOG", "name": "Neogen Corp"},
    {"ticker": "NERV", "name": "Minerva Neurosciences, Inc."},
    {"ticker": "NESR", "name": "National Energy Services Reunited Corp."},
    {"ticker": "NEWT", "name": "NewtekOne, Inc."},
    {"ticker": "NEXN", "name": "Nexxen International Ltd."},
    {"ticker": "NEXT", "name": "NextDecade Corp"},
    {"ticker": "NG", "name": "Novagold Resources Inc"},
    {"ticker": "NGNE", "name": "Neurogene Inc."},
    {"ticker": "NGS", "name": "Natural Gas Services Group Inc"},
    {"ticker": "NGVC", "name": "Natural Grocers by Vitamin Cottage, Inc."},
    {"ticker": "NGVT", "name": "Ingevity Corp"},
    {"ticker": "NHC", "name": "National Healthcare Corp"},
    {"ticker": "NHI", "name": "National Health Investors Inc"},
    {"ticker": "NHP", "name": "National Healthcare Properties, Inc."},
    {"ticker": "NIC", "name": "Nicolet Bankshares Inc"},
    {"ticker": "NJR", "name": "New Jersey Resources Corp"},
    {"ticker": "NKSH", "name": "National Bankshares Inc"},
    {"ticker": "NKTR", "name": "Nektar Therapeutics"},
    {"ticker": "NKTX", "name": "Nkarta, Inc."},
    {"ticker": "NL", "name": "Nli Holdings, Inc."},
    {"ticker": "NLOP", "name": "Net Lease Office Properties"},
    {"ticker": "NMAX", "name": "Newsmax Inc."},
    {"ticker": "NMIH", "name": "NMI Holdings, Inc."},
    {"ticker": "NMRA", "name": "Neumora Therapeutics, Inc."},
    {"ticker": "NMRK", "name": "Newmark Group, Inc."},
    {"ticker": "NN", "name": "Nextnav Inc."},
    {"ticker": "NNE", "name": "Nano Nuclear Energy Inc."},
    {"ticker": "NNI", "name": "Nelnet Inc"},
    {"ticker": "NODK", "name": "NI Holdings, Inc."},
    {"ticker": "NOG", "name": "Northern Oil & Gas, Inc."},
    {"ticker": "NOVT", "name": "Novanta Inc"},
    {"ticker": "NP", "name": "Neptune Insurance Holdings Inc."},
    {"ticker": "NPB", "name": "Northpointe Bancshares Inc"},
    {"ticker": "NPCE", "name": "NeuroPace Inc"},
    {"ticker": "NPK", "name": "National Presto Industries Inc"},
    {"ticker": "NPKI", "name": "NPK International Inc."},
    {"ticker": "NPO", "name": "Enpro Inc."},
    {"ticker": "NPWR", "name": "Net Power Inc."},
    {"ticker": "NRC", "name": "Nrc Health"},
    {"ticker": "NRDS", "name": "Nerdwallet, Inc."},
    {"ticker": "NREF", "name": "NexPoint Real Estate Finance, Inc."},
    {"ticker": "NRGV", "name": "Energy Vault Holdings, Inc."},
    {"ticker": "NRIM", "name": "Northrim Bancorp Inc"},
    {"ticker": "NRIX", "name": "Nurix Therapeutics, Inc."},
    {"ticker": "NSIT", "name": "Insight Enterprises Inc"},
    {"ticker": "NSP", "name": "Insperity, Inc."},
    {"ticker": "NSSC", "name": "Napco Security Technologies, Inc"},
    {"ticker": "NTB", "name": "Bank of N.T. Butterfield & Son Ltd"},
    {"ticker": "NTCT", "name": "Netscout Systems Inc"},
    {"ticker": "NTGR", "name": "Netgear, Inc."},
    {"ticker": "NTLA", "name": "Intellia Therapeutics, Inc."},
    {"ticker": "NTST", "name": "NETSTREIT Corp."},
    {"ticker": "NUAI", "name": "New ERA Energy & Digital, Inc."},
    {"ticker": "NUS", "name": "Nu Skin Enterprises, Inc."},
    {"ticker": "NUTX", "name": "Nutex Health Inc."},
    {"ticker": "NUVB", "name": "Nuvation Bio Inc."},
    {"ticker": "NVAX", "name": "Novavax Inc"},
    {"ticker": "NVCR", "name": "NovoCure Ltd"},
    {"ticker": "NVCT", "name": "Nuvectis Pharma, Inc."},
    {"ticker": "NVEC", "name": "Nve Corp"},
    {"ticker": "NVGS", "name": "Navigator Holdings Ltd."},
    {"ticker": "NVRI", "name": "Enviri Corp"},
    {"ticker": "NVTS", "name": "Navitas Semiconductor Corp"},
    {"ticker": "NWBI", "name": "Northwest Bancshares, Inc."},
    {"ticker": "NWE", "name": "NorthWestern Energy Group, Inc."},
    {"ticker": "NWFL", "name": "Norwood Financial Corp"},
    {"ticker": "NWL", "name": "Newell Brands Inc."},
    {"ticker": "NWN", "name": "Northwest Natural Holding Co"},
    {"ticker": "NWPX", "name": "NWPX Infrastructure, Inc."},
    {"ticker": "NX", "name": "Quanex Building Products CORP"},
    {"ticker": "NXDR", "name": "Nextdoor Holdings, Inc."},
    {"ticker": "NXDT", "name": "Nexpoint Diversified Real Estate Trust"},
    {"ticker": "NXH", "name": "Neighborhood Intelligence, Inc."},
    {"ticker": "NXRT", "name": "NexPoint Residential Trust, Inc."},
    {"ticker": "OABI", "name": "OmniAb, Inc."},
    {"ticker": "OBIO", "name": "Orchestra BioMed Holdings, Inc."},
    {"ticker": "OBK", "name": "Origin Bancorp, Inc."},
    {"ticker": "OBT", "name": "Orange County Bancorp, Inc."},
    {"ticker": "OCFC", "name": "Oceanfirst Financial Corp"},
    {"ticker": "OCGN", "name": "Ocugen, Inc."},
    {"ticker": "OCUL", "name": "Ocular Therapeutix, Inc"},
    {"ticker": "ODC", "name": "Oil-Dri Corp of America"},
    {"ticker": "ODD", "name": "Oddity Tech Ltd"},
    {"ticker": "ODTX", "name": "Odyssey Therapeutics, Inc."},
    {"ticker": "OEC", "name": "Orion S.A."},
    {"ticker": "OFG", "name": "Ofg Bancorp"},
    {"ticker": "OFIX", "name": "Orthofix Medical Inc."},
    {"ticker": "OFLX", "name": "Omega Flex, Inc."},
    {"ticker": "OFRM", "name": "Once Upon a Farm, PBC"},
    {"ticker": "OGS", "name": "ONE Gas, Inc."},
    {"ticker": "OI", "name": "O-I Glass, Inc."},
    {"ticker": "OII", "name": "Oceaneering International Inc"},
    {"ticker": "OIS", "name": "Oil States International, Inc"},
    {"ticker": "OKUR", "name": "OnKure Therapeutics, Inc."},
    {"ticker": "OLMA", "name": "Olema Oncology, Inc."},
    {"ticker": "OLP", "name": "One Liberty Properties Inc"},
    {"ticker": "OMCL", "name": "Omnicell, Inc."},
    {"ticker": "OMDA", "name": "Omada Health, Inc."},
    {"ticker": "OMER", "name": "Omeros Corp"},
    {"ticker": "ONB", "name": "Old National Bancorp"},
    {"ticker": "ONDS", "name": "Ondas Inc."},
    {"ticker": "ONEW", "name": "OneWater Marine Inc."},
    {"ticker": "ONIT", "name": "Onity Group Inc."},
    {"ticker": "ONL", "name": "Orion Properties Inc."},
    {"ticker": "ONT", "name": "Onterris, Inc."},
    {"ticker": "OOMA", "name": "Ooma Inc"},
    {"ticker": "OPAL", "name": "OPAL Fuels Inc."},
    {"ticker": "OPBK", "name": "OP Bancorp"},
    {"ticker": "OPCH", "name": "Option Care Health, Inc."},
    {"ticker": "OPEN", "name": "Opendoor Technologies Inc."},
    {"ticker": "OPFI", "name": "OppFi Inc."},
    {"ticker": "OPK", "name": "Opko Health, Inc."},
    {"ticker": "OPLN", "name": "OPENLANE, Inc."},
    {"ticker": "OPRT", "name": "Oportun Financial Corp"},
    {"ticker": "OPTU", "name": "Optimum Communications, Inc."},
    {"ticker": "OPTX", "name": "Syntec Optics Holdings, Inc."},
    {"ticker": "ORA", "name": "Ormat Technologies, Inc."},
    {"ticker": "ORC", "name": "Orchid Island Capital, Inc."},
    {"ticker": "ORGO", "name": "Organogenesis Holdings Inc."},
    {"ticker": "ORIC", "name": "Oric Pharmaceuticals, Inc."},
    {"ticker": "ORKA", "name": "Oruka Therapeutics, Inc."},
    {"ticker": "ORMP", "name": "Oramed Pharmaceuticals Inc."},
    {"ticker": "ORN", "name": "Orion Group Holdings Inc"},
    {"ticker": "ORRF", "name": "Orrstown Financial Services Inc"},
    {"ticker": "OSBC", "name": "Old Second Bancorp Inc"},
    {"ticker": "OSCR", "name": "Oscar Health, Inc."},
    {"ticker": "OSG", "name": "Octave Specialty Group Inc"},
    {"ticker": "OSIS", "name": "Osi Systems Inc"},
    {"ticker": "OSPN", "name": "OneSpan Inc."},
    {"ticker": "OSS", "name": "One Stop Systems, Inc."},
    {"ticker": "OSUR", "name": "Orasure Technologies Inc"},
    {"ticker": "OSW", "name": "ONESPAWORLD HOLDINGS Ltd"},
    {"ticker": "OTTR", "name": "Otter Tail Corp"},
    {"ticker": "OUST", "name": "Ouster, Inc."},
    {"ticker": "OUT", "name": "OUTFRONT Media Inc."},
    {"ticker": "OVBC", "name": "Ohio Valley Banc Corp"},
    {"ticker": "OVID", "name": "Ovid Therapeutics Inc."},
    {"ticker": "OVLY", "name": "Oak Valley Bancorp"},
    {"ticker": "OXM", "name": "Oxford Industries Inc"},
    {"ticker": "PACB", "name": "Pacific Biosciences Of California, Inc."},
    {"ticker": "PACK", "name": "Ranpak Holdings Corp."},
    {"ticker": "PACS", "name": "PACS Group, Inc."},
    {"ticker": "PAGS", "name": "PagSeguro Digital Ltd."},
    {"ticker": "PAHC", "name": "Phibro Animal Health Corp"},
    {"ticker": "PAL", "name": "Proficient Auto Logistics, Inc"},
    {"ticker": "PALI", "name": "Palisade Bio, Inc."},
    {"ticker": "PAMT", "name": "Pamt Corp"},
    {"ticker": "PANL", "name": "Pangaea Logistics Solutions Ltd."},
    {"ticker": "PAR", "name": "Par Technology Corp"},
    {"ticker": "PARR", "name": "Par Pacific Holdings, Inc."},
    {"ticker": "PATK", "name": "Patrick Industries Inc"},
    {"ticker": "PAX", "name": "Patria Investments Ltd"},
    {"ticker": "PAY", "name": "Paymentus Holdings, Inc."},
    {"ticker": "PAYO", "name": "Payoneer Global Inc."},
    {"ticker": "PAYS", "name": "Paysign, Inc."},
    {"ticker": "PBF", "name": "PBF Energy Inc."},
    {"ticker": "PBFS", "name": "Pioneer Bancorp, Inc."},
    {"ticker": "PBH", "name": "Prestige Consumer Healthcare Inc."},
    {"ticker": "PBI", "name": "Pitney Bowes Inc"},
    {"ticker": "PBLS", "name": "Parabilis Medicines, Inc."},
    {"ticker": "PBYI", "name": "Puma Biotechnology, Inc."},
    {"ticker": "PCB", "name": "Pcb Bancorp"},
    {"ticker": "PCRX", "name": "Pacira BioSciences, Inc."},
    {"ticker": "PCT", "name": "PureCycle Technologies, Inc."},
    {"ticker": "PCVX", "name": "Vaxcyte, Inc."},
    {"ticker": "PCYO", "name": "Pure Cycle Corp"},
    {"ticker": "PD", "name": "PagerDuty, Inc."},
    {"ticker": "PDEX", "name": "Pro Dex Inc"},
    {"ticker": "PDFS", "name": "Pdf Solutions Inc"},
    {"ticker": "PDLB", "name": "Ponce Financial Group, Inc."},
    {"ticker": "PDM", "name": "Piedmont Realty Trust, Inc."},
    {"ticker": "PDYN", "name": "Palladyne AI Corp."},
    {"ticker": "PEB", "name": "Pebblebrook Hotel Trust"},
    {"ticker": "PEBK", "name": "Peoples Bancorp Of North Carolina Inc"},
    {"ticker": "PEBO", "name": "Peoples Bancorp Inc"},
    {"ticker": "PECO", "name": "Phillips Edison & Company, Inc."},
    {"ticker": "PENG", "name": "Penguin Solutions, Inc."},
    {"ticker": "PENN", "name": "PENN Entertainment, Inc."},
    {"ticker": "PESI", "name": "Perma Fix Environmental Services Inc"},
    {"ticker": "PFBC", "name": "Preferred Bank"},
    {"ticker": "PFIS", "name": "Peoples Financial Services Corp."},
    {"ticker": "PFS", "name": "Provident Financial Services Inc"},
    {"ticker": "PFSI", "name": "PennyMac Financial Services, Inc."},
    {"ticker": "PGC", "name": "Peapack Gladstone Financial Corp"},
    {"ticker": "PGEN", "name": "Precigen, Inc."},
    {"ticker": "PGNY", "name": "Progyny, Inc."},
    {"ticker": "PHAT", "name": "Phathom Pharmaceuticals, Inc."},
    {"ticker": "PHIN", "name": "Phinia Inc."},
    {"ticker": "PHR", "name": "Phreesia, Inc."},
    {"ticker": "PI", "name": "Impinj Inc"},
    {"ticker": "PII", "name": "Polaris Inc."},
    {"ticker": "PINE", "name": "Alpine Income Property Trust, Inc."},
    {"ticker": "PIPR", "name": "Piper Sandler Companies"},
    {"ticker": "PJT", "name": "PJT Partners Inc."},
    {"ticker": "PK", "name": "Park Hotels & Resorts Inc."},
    {"ticker": "PKBK", "name": "Parke Bancorp, Inc."},
    {"ticker": "PKE", "name": "Park Aerospace Corp"},
    {"ticker": "PKOH", "name": "Park Ohio Holdings Corp"},
    {"ticker": "PLAB", "name": "Photronics Inc"},
    {"ticker": "PLAY", "name": "Dave & Buster's Entertainment, Inc."},
    {"ticker": "PLBC", "name": "Plumas Bancorp"},
    {"ticker": "PLBY", "name": "Playboy, Inc."},
    {"ticker": "PLGO", "name": "Pelagos Insurance Capital Ltd"},
    {"ticker": "PLMR", "name": "Palomar Holdings, Inc."},
    {"ticker": "PLOW", "name": "Douglas Dynamics, Inc"},
    {"ticker": "PLPC", "name": "Preformed Line Products Co"},
    {"ticker": "PLSE", "name": "Pulse Biosciences, Inc."},
    {"ticker": "PLTK", "name": "Playtika Holding Corp."},
    {"ticker": "PLUG", "name": "Plug Power Inc"},
    {"ticker": "PLUS", "name": "Eplus Inc"},
    {"ticker": "PLX", "name": "Protalix BioTherapeutics, Inc."},
    {"ticker": "PLXS", "name": "Plexus Corp"},
    {"ticker": "PMT", "name": "PennyMac Mortgage Investment Trust"},
    {"ticker": "PMTS", "name": "CPI Card Group Inc."},
    {"ticker": "PNRG", "name": "Primeenergy Resources Corp"},
    {"ticker": "PNTG", "name": "Pennant Group, Inc."},
    {"ticker": "POR", "name": "Portland General Electric Co"},
    {"ticker": "POWI", "name": "Power Integrations Inc"},
    {"ticker": "POWW", "name": "Outdoor Holding Co"},
    {"ticker": "PPHC", "name": "Public Policy Holding Company, Inc."},
    {"ticker": "PPIH", "name": "Perma-Pipe International Holdings, Inc."},
    {"ticker": "PPTA", "name": "Perpetua Resources Corp."},
    {"ticker": "PRAA", "name": "Pra Group Inc"},
    {"ticker": "PRAX", "name": "Praxis Precision Medicines, Inc."},
    {"ticker": "PRCH", "name": "Porch Group, Inc."},
    {"ticker": "PRCT", "name": "PROCEPT BioRobotics Corp"},
    {"ticker": "PRDO", "name": "PERDOCEO EDUCATION Corp"},
    {"ticker": "PRG", "name": "PROG Holdings, Inc."},
    {"ticker": "PRGO", "name": "PERRIGO Co plc"},
    {"ticker": "PRGS", "name": "Progress Software Corp"},
    {"ticker": "PRK", "name": "Park National Corp"},
    {"ticker": "PRKS", "name": "United Parks & Resorts Inc."},
    {"ticker": "PRLB", "name": "Proto Labs Inc"},
    {"ticker": "PRLD", "name": "Prelude Therapeutics Inc"},
    {"ticker": "PRM", "name": "Perimeter Group Inc."},
    {"ticker": "PRME", "name": "Prime Medicine, Inc."},
    {"ticker": "PROK", "name": "Prokidney Corp."},
    {"ticker": "PRSU", "name": "Pursuit Attractions & Hospitality, Inc."},
    {"ticker": "PRTA", "name": "Prothena Corp Public Ltd Co"},
    {"ticker": "PRTH", "name": "Priority Technology Holdings, Inc."},
    {"ticker": "PRVA", "name": "Privia Health Group, Inc."},
    {"ticker": "PSFE", "name": "Paysafe Ltd"},
    {"ticker": "PSIX", "name": "Power Solutions International, Inc."},
    {"ticker": "PSMT", "name": "Pricesmart Inc"},
    {"ticker": "PSNL", "name": "Personalis, Inc."},
    {"ticker": "PSTL", "name": "Postal Realty Trust, Inc."},
    {"ticker": "PTCT", "name": "Ptc Therapeutics, Inc."},
    {"ticker": "PTEN", "name": "Patterson Uti Energy Inc"},
    {"ticker": "PTGX", "name": "Protagonist Therapeutics, Inc"},
    {"ticker": "PTLO", "name": "Portillo's Inc."},
    {"ticker": "PTON", "name": "Peloton Interactive, Inc."},
    {"ticker": "PTRN", "name": "Pattern Group Inc."},
    {"ticker": "PUBM", "name": "PubMatic, Inc."},
    {"ticker": "PUMP", "name": "ProPetro Holding Corp."},
    {"ticker": "PURR", "name": "Hyperliquid Strategies Inc"},
    {"ticker": "PVLA", "name": "Palvella Therapeutics, Inc."},
    {"ticker": "PWP", "name": "Perella Weinberg Partners"},
    {"ticker": "PXED", "name": "Phoenix Education Partners, Inc."},
    {"ticker": "PZZA", "name": "Papa Johns International Inc"},
    {"ticker": "QBTS", "name": "D-Wave Quantum Inc."},
    {"ticker": "QCRH", "name": "Qcr Holdings Inc"},
    {"ticker": "QDEL", "name": "QuidelOrtho Corp"},
    {"ticker": "QLYS", "name": "Qualys, Inc."},
    {"ticker": "QNST", "name": "Quinstreet, Inc"},
    {"ticker": "QTRX", "name": "Quanterix Corp"},
    {"ticker": "QTWO", "name": "Q2 Holdings, Inc."},
    {"ticker": "QUAD", "name": "Quad/Graphics, Inc."},
    {"ticker": "QUBT", "name": "Quantum Computing Inc."},
    {"ticker": "QUIK", "name": "QUICKLOGIC Corp"},
    {"ticker": "QUIT", "name": "ACHIEVE LIFE SCIENCES"},
    {"ticker": "RAIL", "name": "FreightCar America, Inc."},
    {"ticker": "RAPP", "name": "Rapport Therapeutics, Inc."},
    {"ticker": "RARE", "name": "Ultragenyx Pharmaceutical Inc."},
    {"ticker": "RBB", "name": "RBB Bancorp"},
    {"ticker": "RBBN", "name": "Ribbon Communications Inc."},
    {"ticker": "RBCAA", "name": "Republic Bancorp Inc"},
    {"ticker": "RBKB", "name": "Rhinebeck Bancorp, Inc."},
    {"ticker": "RC", "name": "Ready Capital Corp"},
    {"ticker": "RCAT", "name": "Red Cat Holdings, Inc."},
    {"ticker": "RCKT", "name": "Rocket Pharmaceuticals, Inc."},
    {"ticker": "RCKY", "name": "Rocky Brands, Inc."},
    {"ticker": "RCMT", "name": "Rcm Technologies, Inc."},
    {"ticker": "RCUS", "name": "Arcus Biosciences, Inc."},
    {"ticker": "RDN", "name": "Radian Group Inc"},
    {"ticker": "RDNT", "name": "RadNet, Inc."},
    {"ticker": "RDNW", "name": "RideNow Group, Inc."},
    {"ticker": "RDVT", "name": "Red Violet, Inc."},
    {"ticker": "RDW", "name": "Redwire Corp"},
    {"ticker": "RDZN", "name": "Roadzen Inc."},
    {"ticker": "REA", "name": "Rare Earths Americas, Inc."},
    {"ticker": "REAL", "name": "TheRealReal, Inc."},
    {"ticker": "REAX", "name": "Real REMAX Group Inc."},
    {"ticker": "REF", "name": "Reformation Inc."},
    {"ticker": "REFI", "name": "Chicago Atlantic Real Estate Finance, Inc."},
    {"ticker": "REI", "name": "Ring Energy, Inc."},
    {"ticker": "RELL", "name": "Richardson Electronics, Ltd."},
    {"ticker": "RELY", "name": "Remitly Global, Inc."},
    {"ticker": "RENT", "name": "Rent the Runway, Inc."},
    {"ticker": "REPL", "name": "Replimune Group, Inc."},
    {"ticker": "REPX", "name": "Riley Exploration Permian, Inc."},
    {"ticker": "RES", "name": "Rpc Inc"},
    {"ticker": "REX", "name": "REX AMERICAN RESOURCES Corp"},
    {"ticker": "REZI", "name": "Resideo Technologies, Inc."},
    {"ticker": "RFIL", "name": "R F Industries Ltd"},
    {"ticker": "RGCO", "name": "Rgc Resources Inc"},
    {"ticker": "RGNX", "name": "REGENXBIO Inc."},
    {"ticker": "RGR", "name": "Sturm Ruger & Co Inc"},
    {"ticker": "RGTI", "name": "Rigetti Computing, Inc."},
    {"ticker": "RH", "name": "Rh"},
    {"ticker": "RHLD", "name": "Resolute Holdings Management, Inc."},
    {"ticker": "RHP", "name": "Ryman Hospitality Properties, Inc."},
    {"ticker": "RICK", "name": "Rci Hospitality Holdings, Inc."},
    {"ticker": "RIG", "name": "Transocean Ltd."},
    {"ticker": "RIGL", "name": "Rigel Pharmaceuticals Inc"},
    {"ticker": "RILY", "name": "BRC Group Holdings, Inc."},
    {"ticker": "RIOT", "name": "Riot Platforms, Inc."},
    {"ticker": "RJET", "name": "Republic Airways Holdings Inc."},
    {"ticker": "RLAY", "name": "Relay Therapeutics, Inc."},
    {"ticker": "RLGT", "name": "Radiant Logistics, Inc"},
    {"ticker": "RLJ", "name": "RLJ Lodging Trust"},
    {"ticker": "RLMD", "name": "Relmada Therapeutics, Inc."},
    {"ticker": "RM", "name": "Regional Management Corp."},
    {"ticker": "RMBI", "name": "Richmond Mutual Bancorporation, Inc."},
    {"ticker": "RMNI", "name": "Rimini Street, Inc."},
    {"ticker": "RMR", "name": "Rmr Group Inc."},
    {"ticker": "RNA", "name": "Atrium Therapeutics, Inc."},
    {"ticker": "RNAC", "name": "Cartesian Therapeutics, Inc."},
    {"ticker": "RNGR", "name": "Ranger Energy Services, Inc."},
    {"ticker": "RNST", "name": "Renasant Corp"},
    {"ticker": "ROAD", "name": "Construction Partners, Inc."},
    {"ticker": "ROCK", "name": "Gibraltar Industries, Inc."},
    {"ticker": "ROG", "name": "Rogers Corp"},
    {"ticker": "ROOT", "name": "Root, Inc."},
    {"ticker": "RPAY", "name": "Repay Holdings Corp"},
    {"ticker": "RPC", "name": "Ridgepost Capital, Inc."},
    {"ticker": "RPD", "name": "Rapid7, Inc."},
    {"ticker": "RR", "name": "Richtech Robotics Inc."},
    {"ticker": "RRBI", "name": "Red River Bancshares Inc"},
    {"ticker": "RRR", "name": "Red Rock Resorts, Inc."},
    {"ticker": "RSI", "name": "Rush Street Interactive, Inc."},
    {"ticker": "RSVR", "name": "Reservoir Media, Inc."},
    {"ticker": "RUM", "name": "RUM Group Inc."},
    {"ticker": "RUN", "name": "Sunrun Inc."},
    {"ticker": "RUSHA", "name": "Rush Enterprises Inc Tx"},
    {"ticker": "RUSHB", "name": "Rush Enterprises Inc Tx"},
    {"ticker": "RVLV", "name": "Revolve Group, Inc."},
    {"ticker": "RWT", "name": "Redwood Trust Inc"},
    {"ticker": "RXO", "name": "RXO, Inc."},
    {"ticker": "RXRX", "name": "Recursion Pharmaceuticals, Inc."},
    {"ticker": "RXST", "name": "RxSight, Inc."},
    {"ticker": "RXT", "name": "Rackspace Technology, Inc."},
    {"ticker": "RYAM", "name": "Rayonier Advanced Materials Inc."},
    {"ticker": "RYTM", "name": "Rhythm Pharmaceuticals, Inc."},
    {"ticker": "RYZ", "name": "Ryerson Holding Corp"},
    {"ticker": "RZLT", "name": "Rezolute, Inc."},
    {"ticker": "SABR", "name": "Sabre Corp"},
    {"ticker": "SABS", "name": "SAB Biotherapeutics, Inc."},
    {"ticker": "SAFE", "name": "Safehold Inc."},
    {"ticker": "SAFT", "name": "Safety Insurance Group Inc"},
    {"ticker": "SAH", "name": "Sonic Automotive Inc"},
    {"ticker": "SAM", "name": "Boston Beer Co Inc"},
    {"ticker": "SAMG", "name": "Silvercrest Asset Management Group Inc."},
    {"ticker": "SANA", "name": "Sana Biotechnology, Inc."},
    {"ticker": "SATL", "name": "Satellogic Inc."},
    {"ticker": "SB", "name": "Safe Bulkers, Inc."},
    {"ticker": "SBC", "name": "SBC Medical Group Holdings Inc"},
    {"ticker": "SBCF", "name": "Seacoast Banking Corp Of Florida"},
    {"ticker": "SBET", "name": "Sharplink, Inc."},
    {"ticker": "SBGI", "name": "Sinclair, Inc."},
    {"ticker": "SBH", "name": "Sally Beauty Holdings, Inc."},
    {"ticker": "SBMT", "name": "Silver Bow Mining Corp."},
    {"ticker": "SBRA", "name": "Sabra Health Care REIT, Inc."},
    {"ticker": "SBSI", "name": "Southside Bancshares Inc"},
    {"ticker": "SCHL", "name": "Scholastic Corp"},
    {"ticker": "SCL", "name": "Stepan Co"},
    {"ticker": "SCSC", "name": "Scansource, Inc."},
    {"ticker": "SCTX", "name": "Scribe Therapeutics, Inc."},
    {"ticker": "SD", "name": "Sandridge Energy Inc"},
    {"ticker": "SDGR", "name": "Schrodinger, Inc."},
    {"ticker": "SDRL", "name": "SEADRILL Ltd"},
    {"ticker": "SEG", "name": "Seaport Entertainment Group Inc."},
    {"ticker": "SEI", "name": "Solaris Energy Infrastructure, Inc."},
    {"ticker": "SENEA", "name": "Seneca Foods Corp"},
    {"ticker": "SENS", "name": "Senseonics Holdings, Inc."},
    {"ticker": "SEPN", "name": "Septerna, Inc."},
    {"ticker": "SERV", "name": "Serve Robotics Inc."},
    {"ticker": "SES", "name": "SES AI Corp"},
    {"ticker": "SEVN", "name": "Seven Hills Realty Trust"},
    {"ticker": "SEZL", "name": "Sezzle Inc."},
    {"ticker": "SFBS", "name": "ServisFirst Bancshares, Inc."},
    {"ticker": "SFIX", "name": "Stitch Fix, Inc."},
    {"ticker": "SFL", "name": "SFL Corp Ltd."},
    {"ticker": "SFNC", "name": "Simmons First National Corp"},
    {"ticker": "SFST", "name": "Southern First Bancshares Inc"},
    {"ticker": "SG", "name": "Sweetgreen, Inc."},
    {"ticker": "SGC", "name": "Superior Group Of Companies, Inc."},
    {"ticker": "SGHC", "name": "Super Group (SGHC) Ltd"},
    {"ticker": "SGHT", "name": "Sight Sciences, Inc."},
    {"ticker": "SGMT", "name": "Sagimet Biosciences Inc."},
    {"ticker": "SGP", "name": "SpyGlass Pharma, Inc."},
    {"ticker": "SGRY", "name": "Surgery Partners, Inc."},
    {"ticker": "SHAK", "name": "Shake Shack Inc."},
    {"ticker": "SHAZ", "name": "SharonAI Holdings Inc."},
    {"ticker": "SHBI", "name": "Shore Bancshares Inc"},
    {"ticker": "SHEN", "name": "Shenandoah Telecommunications Co"},
    {"ticker": "SHIM", "name": "Shimmick Corp"},
    {"ticker": "SHLS", "name": "Shoals Technologies Group, Inc."},
    {"ticker": "SHO", "name": "Sunstone Hotel Investors, Inc."},
    {"ticker": "SHOE", "name": "Shoe Station Group Inc"},
    {"ticker": "SHOO", "name": "Steven Madden, Ltd."},
    {"ticker": "SI", "name": "Shoulder Innovations, Inc."},
    {"ticker": "SIBN", "name": "SI-BONE, Inc."},
    {"ticker": "SIDU", "name": "Sidus Space Inc."},
    {"ticker": "SIG", "name": "Signet Jewelers Ltd"},
    {"ticker": "SIGA", "name": "Siga Technologies Inc"},
    {"ticker": "SIGI", "name": "Selective Insurance Group Inc"},
    {"ticker": "SION", "name": "Sionna Therapeutics, Inc."},
    {"ticker": "SITC", "name": "SITE Centers Corp."},
    {"ticker": "SKT", "name": "Tanger Inc."},
    {"ticker": "SKWD", "name": "Skyward Specialty Insurance Group, Inc."},
    {"ticker": "SKY", "name": "Champion Homes, Inc."},
    {"ticker": "SKYH", "name": "Sky Harbour Group Corp"},
    {"ticker": "SKYW", "name": "Skywest Inc"},
    {"ticker": "SLAB", "name": "Silicon Laboratories Inc."},
    {"ticker": "SLDB", "name": "Solid Biosciences Inc."},
    {"ticker": "SLDE", "name": "Slide Insurance Holdings, Inc."},
    {"ticker": "SLDP", "name": "Solid Power, Inc."},
    {"ticker": "SLG", "name": "Sl Green Realty Corp"},
    {"ticker": "SLNH", "name": "Soluna Holdings, Inc"},
    {"ticker": "SLS", "name": "SELLAS Life Sciences Group, Inc."},
    {"ticker": "SLVM", "name": "Sylvamo Corp"},
    {"ticker": "SM", "name": "SM Energy Co"},
    {"ticker": "SMA", "name": "SmartStop Self Storage REIT, Inc."},
    {"ticker": "SMBC", "name": "Southern Missouri Bancorp, Inc."},
    {"ticker": "SMBK", "name": "Smartfinancial Inc."},
    {"ticker": "SMC", "name": "Summit Midstream Corp"},
    {"ticker": "SMHI", "name": "SEACOR Marine Holdings Inc."},
    {"ticker": "SMID", "name": "Smith Midland Corp"},
    {"ticker": "SMP", "name": "Standard Motor Products, Inc."},
    {"ticker": "SMPL", "name": "Simply Good Foods Co"},
    {"ticker": "SMR", "name": "NUSCALE POWER Corp"},
    {"ticker": "SMRT", "name": "SmartRent, Inc."},
    {"ticker": "SMTI", "name": "Sanara MedTech Inc."},
    {"ticker": "SND", "name": "Smart Sand, Inc."},
    {"ticker": "SNDA", "name": "Sonida Senior Living, Inc."},
    {"ticker": "SNDX", "name": "Syndax Pharmaceuticals Inc"},
    {"ticker": "SNEX", "name": "StoneX Group Inc."},
    {"ticker": "SNFCA", "name": "Security National Financial Corp"},
    {"ticker": "SOC", "name": "Sable Offshore Corp."},
    {"ticker": "SONO", "name": "Sonos Inc"},
    {"ticker": "SOUN", "name": "Soundhound Ai, Inc."},
    {"ticker": "SPB", "name": "Spectrum Brands Holdings, Inc."},
    {"ticker": "SPCE", "name": "Virgin Galactic Holdings, Inc"},
    {"ticker": "SPFI", "name": "South Plains Financial, Inc."},
    {"ticker": "SPHR", "name": "Sphere Entertainment Co."},
    {"ticker": "SPIR", "name": "Spire Global, Inc."},
    {"ticker": "SPNT", "name": "SiriusPoint Ltd"},
    {"ticker": "SPOK", "name": "Spok Holdings, Inc"},
    {"ticker": "SPRB", "name": "Spruce Biosciences, Inc."},
    {"ticker": "SPRY", "name": "ARS Pharmaceuticals, Inc."},
    {"ticker": "SPSC", "name": "Sps Commerce Inc"},
    {"ticker": "SPT", "name": "Sprout Social, Inc."},
    {"ticker": "SPTX", "name": "Seaport Therapeutics, Inc."},
    {"ticker": "SR", "name": "Spire Inc"},
    {"ticker": "SRBK", "name": "SR Bancorp, Inc."},
    {"ticker": "SRCE", "name": "1St Source Corp"},
    {"ticker": "SRI", "name": "Stoneridge Inc"},
    {"ticker": "SRPT", "name": "Sarepta Therapeutics, Inc."},
    {"ticker": "SRRK", "name": "Scholar Rock Holding Corp"},
    {"ticker": "SRTA", "name": "Strata Critical Medical, Inc."},
    {"ticker": "SRZN", "name": "Surrozen, Inc."},
    {"ticker": "SSMR", "name": "Sunshine Silver Mining & Refining Co"},
    {"ticker": "SSP", "name": "E.W. SCRIPPS Co"},
    {"ticker": "SSRM", "name": "Ssr Mining Inc."},
    {"ticker": "SSTK", "name": "Shutterstock, Inc."},
    {"ticker": "STAA", "name": "Staar Surgical Co"},
    {"ticker": "STBA", "name": "S&T Bancorp Inc"},
    {"ticker": "STC", "name": "Stewart Information Services Corp"},
    {"ticker": "STEP", "name": "StepStone Group Inc."},
    {"ticker": "STGW", "name": "Stagwell Inc"},
    {"ticker": "STLN", "name": "Starling Oncology, Inc."},
    {"ticker": "STNE", "name": "StoneCo Ltd."},
    {"ticker": "STNG", "name": "Scorpio Tankers Inc."},
    {"ticker": "STOK", "name": "Stoke Therapeutics, Inc."},
    {"ticker": "STRA", "name": "Strategic Education, Inc."},
    {"ticker": "STRO", "name": "Sutro Biopharma, Inc."},
    {"ticker": "STRT", "name": "Strattec Security Corp"},
    {"ticker": "STRW", "name": "Strawberry Fields REIT, Inc."},
    {"ticker": "STRZ", "name": "Starz Entertainment Corp"},
    {"ticker": "STTK", "name": "Shattuck Labs, Inc."},
    {"ticker": "STUB", "name": "StubHub Holdings, Inc."},
    {"ticker": "STXS", "name": "Stereotaxis, Inc."},
    {"ticker": "SUJA", "name": "Suja Life, Inc."},
    {"ticker": "SUPN", "name": "Supernus, Inc."},
    {"ticker": "SVC", "name": "Service Properties Trust"},
    {"ticker": "SVCO", "name": "Silvaco Group, Inc."},
    {"ticker": "SVIA", "name": "Silvia, Inc."},
    {"ticker": "SVRA", "name": "Savara Inc"},
    {"ticker": "SVV", "name": "Savers Value Village, Inc."},
    {"ticker": "SWBI", "name": "Smith & Wesson Brands, Inc."},
    {"ticker": "SWIM", "name": "Latham Group, Inc."},
    {"ticker": "SWMR", "name": "Swarmer, Inc"},
    {"ticker": "SWX", "name": "Southwest Gas Holdings, Inc."},
    {"ticker": "SXC", "name": "SunCoke Energy, Inc."},
    {"ticker": "SXI", "name": "Standex International Corp"},
    {"ticker": "SXT", "name": "Sensient Technologies Corp"},
    {"ticker": "SYBT", "name": "Stock Yards Bancorp, Inc."},
    {"ticker": "SYNA", "name": "SYNAPTICS Inc"},
    {"ticker": "SYRE", "name": "Spyre Therapeutics, Inc."},
    {"ticker": "TALO", "name": "Talos Energy Inc."},
    {"ticker": "TARA", "name": "Protara Therapeutics, Inc."},
    {"ticker": "TARS", "name": "Tarsus Pharmaceuticals, Inc."},
    {"ticker": "TATT", "name": "Tat Technologies Ltd"},
    {"ticker": "TAYD", "name": "Taylor Devices, Inc."},
    {"ticker": "TBBK", "name": "Bancorp, Inc."},
    {"ticker": "TBCH", "name": "Turtle Beach Corp"},
    {"ticker": "TBI", "name": "TrueBlue, Inc."},
    {"ticker": "TBLA", "name": "Taboola.com Ltd."},
    {"ticker": "TCBK", "name": "Trico Bancshares"},
    {"ticker": "TCBX", "name": "Third Coast Bancshares, Inc."},
    {"ticker": "TCI", "name": "Transcontinental Realty Investors Inc"},
    {"ticker": "TCMD", "name": "Tactile Systems Technology Inc"},
    {"ticker": "TCX", "name": "Tucows Inc"},
    {"ticker": "TDAY", "name": "USA TODAY Co., Inc."},
    {"ticker": "TDC", "name": "Teradata Corp"},
    {"ticker": "TDOC", "name": "Teladoc Health, Inc."},
    {"ticker": "TDS", "name": "Telephone & Data Systems Inc"},
    {"ticker": "TDUP", "name": "ThredUp Inc."},
    {"ticker": "TDW", "name": "Tidewater Inc"},
    {"ticker": "TE", "name": "T1 Energy Inc."},
    {"ticker": "TECX", "name": "Tectonic Therapeutic, Inc."},
    {"ticker": "TENB", "name": "Tenable Holdings, Inc."},
    {"ticker": "TENX", "name": "Tenax Therapeutics, Inc."},
    {"ticker": "TEX", "name": "Terex Corp"},
    {"ticker": "TFIN", "name": "Triumph Financial, Inc."},
    {"ticker": "TG", "name": "Tredegar Corp"},
    {"ticker": "TGLS", "name": "Tecnoglass Holdings Inc."},
    {"ticker": "TGTX", "name": "Tg Therapeutics, Inc."},
    {"ticker": "TH", "name": "Target Hospitality Corp."},
    {"ticker": "THFF", "name": "First Financial Corp"},
    {"ticker": "THRM", "name": "Gentherm Inc"},
    {"ticker": "THRY", "name": "Thryv Holdings, Inc."},
    {"ticker": "TIC", "name": "TIC Solutions, Inc."},
    {"ticker": "TILE", "name": "Interface Inc"},
    {"ticker": "TIPT", "name": "Tiptree Inc."},
    {"ticker": "TITN", "name": "Titan Machinery Inc."},
    {"ticker": "TK", "name": "Teekay Corp Ltd"},
    {"ticker": "TKNO", "name": "Alpha Teknova, Inc."},
    {"ticker": "TLS", "name": "Telos Corp"},
    {"ticker": "TLSI", "name": "TriSalus Life Sciences, Inc."},
    {"ticker": "TMDX", "name": "TransMedics Group, Inc."},
    {"ticker": "TMP", "name": "Tompkins Financial Corp"},
    {"ticker": "TNC", "name": "Tennant Co"},
    {"ticker": "TNDM", "name": "Tandem Diabetes Care Inc"},
    {"ticker": "TNET", "name": "Trinet Group, Inc."},
    {"ticker": "TNGX", "name": "Tango Therapeutics, Inc."},
    {"ticker": "TNK", "name": "Teekay Tankers Ltd."},
    {"ticker": "TNXP", "name": "Tonix Pharmaceuticals Holding Corp."},
    {"ticker": "TOWN", "name": "TOWNEBANK"},
    {"ticker": "TOYO", "name": "TOYO Co., Ltd"},
    {"ticker": "TPB", "name": "Turning Point Brands, Inc."},
    {"ticker": "TPC", "name": "Tutor Perini Corp"},
    {"ticker": "TRAK", "name": "ReposiTrak, Inc."},
    {"ticker": "TRAX", "name": "First Tracks Biotherapeutics, Inc."},
    {"ticker": "TRC", "name": "Tejon Ranch Co"},
    {"ticker": "TRDA", "name": "Entrada Therapeutics, Inc."},
    {"ticker": "TREE", "name": "LendingTree, Inc."},
    {"ticker": "TRIP", "name": "TripAdvisor, Inc."},
    {"ticker": "TRMK", "name": "Trustmark Corp"},
    {"ticker": "TRN", "name": "Trinity Industries Inc"},
    {"ticker": "TRNO", "name": "Terreno Realty Corp"},
    {"ticker": "TRNS", "name": "Transcat Inc"},
    {"ticker": "TRON", "name": "Tron Inc."},
    {"ticker": "TROX", "name": "Tronox Holdings plc"},
    {"ticker": "TRS", "name": "Trimas Corp"},
    {"ticker": "TRST", "name": "Trustco Bank Corp N Y"},
    {"ticker": "TRTX", "name": "TPG RE Finance Trust, Inc."},
    {"ticker": "TRUP", "name": "Trupanion, Inc."},
    {"ticker": "TRVI", "name": "Trevi Therapeutics, Inc."},
    {"ticker": "TSBK", "name": "Timberland Bancorp Inc"},
    {"ticker": "TSHA", "name": "Taysha Gene Therapies, Inc."},
    {"ticker": "TSSI", "name": "TSS, Inc."},
    {"ticker": "TTAM", "name": "Titan America SA"},
    {"ticker": "TTAN", "name": "ServiceTitan, Inc."},
    {"ticker": "TTGT", "name": "TechTarget, Inc."},
    {"ticker": "TTI", "name": "Tetra Technologies Inc"},
    {"ticker": "TVTX", "name": "Travere Therapeutics, Inc."},
    {"ticker": "TWI", "name": "Titan International Inc"},
    {"ticker": "TWIN", "name": "Twin Disc Inc"},
    {"ticker": "TWST", "name": "Twist Bioscience Corp"},
    {"ticker": "TXCP", "name": "Texas Capital Bancshares Inc"},
    {"ticker": "TXG", "name": "10x Genomics, Inc."},
    {"ticker": "TXNM", "name": "Txnm Energy Inc"},
    {"ticker": "TYGO", "name": "Tigo Energy, Inc."},
    {"ticker": "TYRA", "name": "Tyra Biosciences, Inc."},
    {"ticker": "UA", "name": "Under Armour, Inc."},
    {"ticker": "UAA", "name": "Under Armour, Inc."},
    {"ticker": "UAMY", "name": "United States Antimony Corp"},
    {"ticker": "UBSI", "name": "United Bankshares Inc"},
    {"ticker": "UCB", "name": "United Community Banks Inc"},
    {"ticker": "UCTT", "name": "Ultra Clean Holdings, Inc."},
    {"ticker": "UE", "name": "Urban Edge Properties"},
    {"ticker": "UEC", "name": "Uranium Energy Corp"},
    {"ticker": "UFCS", "name": "United Fire Group Inc"},
    {"ticker": "UFPI", "name": "Ufp Industries Inc"},
    {"ticker": "UFPT", "name": "Ufp Technologies Inc"},
    {"ticker": "UHT", "name": "Universal Health Realty Income Trust"},
    {"ticker": "UIS", "name": "Unisys Corp"},
    {"ticker": "ULCC", "name": "Frontier Group Holdings, Inc."},
    {"ticker": "ULH", "name": "Universal Logistics Holdings, Inc."},
    {"ticker": "UMAC", "name": "Unusual Machines, Inc."},
    {"ticker": "UMBF", "name": "Umb Financial Corp"},
    {"ticker": "UMH", "name": "Umh Properties, Inc."},
    {"ticker": "UNCY", "name": "Unicycive Therapeutics, Inc."},
    {"ticker": "UNF", "name": "Unifirst Corp"},
    {"ticker": "UNFI", "name": "United Natural Foods Inc"},
    {"ticker": "UNIT", "name": "Uniti Group Inc."},
    {"ticker": "UNTY", "name": "Unity Bancorp Inc"},
    {"ticker": "UP", "name": "Wheels Up Experience Inc."},
    {"ticker": "UPB", "name": "Upstream Bio, Inc."},
    {"ticker": "UPBD", "name": "Upbound Group, Inc."},
    {"ticker": "UPST", "name": "Upstart Holdings, Inc."},
    {"ticker": "UPWK", "name": "Upwork, Inc"},
    {"ticker": "URBN", "name": "Urban Outfitters Inc"},
    {"ticker": "URG", "name": "Ur-Energy Inc"},
    {"ticker": "URGN", "name": "UroGen Pharma Ltd."},
    {"ticker": "USAR", "name": "USA Rare Earth, Inc."},
    {"ticker": "USAU", "name": "U.S. Gold Corp."},
    {"ticker": "USCB", "name": "Uscb Financial Holdings, Inc."},
    {"ticker": "USGO", "name": "U.S. GoldMining Inc."},
    {"ticker": "USLM", "name": "United States Lime & Minerals Inc"},
    {"ticker": "USNA", "name": "Usana Health Sciences Inc"},
    {"ticker": "USPH", "name": "U S Physical Therapy Inc"},
    {"ticker": "UTI", "name": "Universal Technical Institute Inc"},
    {"ticker": "UTL", "name": "Unitil Corp"},
    {"ticker": "UTMD", "name": "Utah Medical Products Inc"},
    {"ticker": "UTZ", "name": "Utz Brands, Inc."},
    {"ticker": "UUUU", "name": "Energy Fuels Inc"},
    {"ticker": "UVE", "name": "Universal Insurance Holdings, Inc."},
    {"ticker": "UVSP", "name": "UNIVEST FINANCIAL Corp"},
    {"ticker": "UVV", "name": "Universal Corp"},
    {"ticker": "VABK", "name": "Virginia National Bankshares Corp"},
    {"ticker": "VAC", "name": "MARRIOTT VACATIONS WORLDWIDE Corp"},
    {"ticker": "VAL", "name": "Valaris Ltd"},
    {"ticker": "VALU", "name": "Value Line Inc"},
    {"ticker": "VATE", "name": "INNOVATE Corp."},
    {"ticker": "VC", "name": "Visteon Corp"},
    {"ticker": "VCEL", "name": "Vericel Corp"},
    {"ticker": "VCTR", "name": "Victory Capital Holdings, Inc."},
    {"ticker": "VCYT", "name": "Veracyte, Inc."},
    {"ticker": "VECO", "name": "Veeco Instruments Inc"},
    {"ticker": "VEL", "name": "Velocity Financial, Inc."},
    {"ticker": "VELO", "name": "Velo3D, Inc."},
    {"ticker": "VENU", "name": "Venu Holding Corp"},
    {"ticker": "VERA", "name": "Vera Therapeutics, Inc."},
    {"ticker": "VERI", "name": "Veritone, Inc."},
    {"ticker": "VERX", "name": "Vertex, Inc."},
    {"ticker": "VGNT", "name": "Versigent PLC"},
    {"ticker": "VGZ", "name": "Vista Gold Corp"},
    {"ticker": "VHI", "name": "Valhi Inc"},
    {"ticker": "VIA", "name": "Via Transportation, Inc."},
    {"ticker": "VIR", "name": "Vir Biotechnology, Inc."},
    {"ticker": "VISN", "name": "Vistance Networks, Inc."},
    {"ticker": "VITL", "name": "Vital Farms, Inc."},
    {"ticker": "VLGEA", "name": "Village Super Market Inc"},
    {"ticker": "VLY", "name": "Valley National Bancorp"},
    {"ticker": "VMD", "name": "Viemed Healthcare, Inc."},
    {"ticker": "VNDA", "name": "Vanda Pharmaceuticals Inc."},
    {"ticker": "VOR", "name": "Vor Biopharma Inc."},
    {"ticker": "VOXR", "name": "Vox Royalty Corp."},
    {"ticker": "VOYG", "name": "Voyager Technologies, Inc."},
    {"ticker": "VPG", "name": "Vishay Precision Group, Inc."},
    {"ticker": "VRDN", "name": "Viridian Therapeutics, Inc.\\DE"},
    {"ticker": "VREX", "name": "Varex Imaging Corp"},
    {"ticker": "VRNS", "name": "Varonis Systems Inc"},
    {"ticker": "VRRM", "name": "VERRA MOBILITY Corp"},
    {"ticker": "VRTS", "name": "Virtus Investment Partners, Inc."},
    {"ticker": "VSAT", "name": "Viasat Inc"},
    {"ticker": "VSEC", "name": "Vse Corp"},
    {"ticker": "VSH", "name": "Vishay Intertechnology Inc"},
    {"ticker": "VSTM", "name": "Verastem, Inc."},
    {"ticker": "VSTS", "name": "Vestis Corp"},
    {"ticker": "VSXY", "name": "Victoria's Secret & Co."},
    {"ticker": "VTOL", "name": "Bristow Group Inc."},
    {"ticker": "VTS", "name": "Vitesse Energy, Inc."},
    {"ticker": "VUECF", "name": "Verdera Energy Corp."},
    {"ticker": "VUZI", "name": "Vuzix Corp"},
    {"ticker": "VVX", "name": "V2X, Inc."},
    {"ticker": "VYGR", "name": "Voyager Therapeutics, Inc."},
    {"ticker": "VYX", "name": "NCR Voyix Corp"},
    {"ticker": "WABC", "name": "Westamerica Bancorporation"},
    {"ticker": "WAFD", "name": "Wafd Inc"},
    {"ticker": "WASH", "name": "Washington Trust Bancorp Inc"},
    {"ticker": "WATT", "name": "Energous Corp"},
    {"ticker": "WAY", "name": "Waystar Holding Corp."},
    {"ticker": "WBTN", "name": "WEBTOON Entertainment Inc."},
    {"ticker": "WD", "name": "Walker & Dunlop, Inc."},
    {"ticker": "WDFC", "name": "Wd 40 Co"},
    {"ticker": "WEN", "name": "Wendy's Co"},
    {"ticker": "WERN", "name": "Werner Enterprises Inc"},
    {"ticker": "WEST", "name": "Westrock Coffee Co"},
    {"ticker": "WEYS", "name": "Weyco Group Inc"},
    {"ticker": "WGO", "name": "Winnebago Industries Inc"},
    {"ticker": "WGS", "name": "GeneDx Holdings Corp."},
    {"ticker": "WHD", "name": "Cactus, Inc."},
    {"ticker": "WHG", "name": "Westwood Holdings Group Inc"},
    {"ticker": "WHK", "name": "WhiteHawk Minerals Corp."},
    {"ticker": "WHWK", "name": "Whitehawk Therapeutics, Inc."},
    {"ticker": "WINA", "name": "Winmark Corp"},
    {"ticker": "WK", "name": "Workiva Inc"},
    {"ticker": "WKC", "name": "World Kinect Corp"},
    {"ticker": "WLDN", "name": "Willdan Group, Inc."},
    {"ticker": "WLFC", "name": "Willis Lease Finance Corp"},
    {"ticker": "WLTH", "name": "Wealthfront Corp"},
    {"ticker": "WLY", "name": "John Wiley & Sons, Inc."},
    {"ticker": "WMK", "name": "Weis Markets Inc"},
    {"ticker": "WNC", "name": "WABASH NATIONAL Corp"},
    {"ticker": "WNEB", "name": "Western New England Bancorp, Inc."},
    {"ticker": "WOLF", "name": "Wolfspeed, Inc."},
    {"ticker": "WOOF", "name": "Petco Health & Wellness Company, Inc."},
    {"ticker": "WOR", "name": "Worthington Enterprises, Inc."},
    {"ticker": "WRBY", "name": "Warby Parker Inc."},
    {"ticker": "WRLD", "name": "World Acceptance Corp"},
    {"ticker": "WS", "name": "Worthington Steel, Inc."},
    {"ticker": "WSBC", "name": "Wesbanco Inc"},
    {"ticker": "WSBF", "name": "Waterstone Financial, Inc."},
    {"ticker": "WSFS", "name": "Wsfs Financial Corp"},
    {"ticker": "WT", "name": "WisdomTree, Inc."},
    {"ticker": "WTBA", "name": "West Bancorporation Inc"},
    {"ticker": "WTI", "name": "W&T Offshore Inc"},
    {"ticker": "WTTR", "name": "Select Water Solutions, Inc."},
    {"ticker": "WVE", "name": "Wave Life Sciences, Inc."},
    {"ticker": "WWW", "name": "Wolverine World Wide Inc"},
    {"ticker": "WYFI", "name": "WhiteFiber, Inc."},
    {"ticker": "XENE", "name": "Xenon Pharmaceuticals Inc."},
    {"ticker": "XERS", "name": "Xeris Biopharma Holdings, Inc."},
    {"ticker": "XFOR", "name": "X4 Pharmaceuticals, Inc"},
    {"ticker": "XHR", "name": "Xenia Hotels & Resorts, Inc."},
    {"ticker": "XMAX", "name": "XMax Inc."},
    {"ticker": "XMTR", "name": "Xometry, Inc."},
    {"ticker": "XNCR", "name": "Xencor Inc"},
    {"ticker": "XPEL", "name": "XPEL, Inc."},
    {"ticker": "XPER", "name": "Xperi Inc."},
    {"ticker": "XPOF", "name": "Xponential Fitness, Inc."},
    {"ticker": "XPRO", "name": "Expro Ltd"},
    {"ticker": "XRAY", "name": "DENTSPLY SIRONA Inc."},
    {"ticker": "XRN", "name": "Chiron Real Estate Inc."},
    {"ticker": "XRX", "name": "Xerox Holdings Corp"},
    {"ticker": "XZO", "name": "Exzeo Group, Inc."},
    {"ticker": "YELP", "name": "Yelp Inc"},
    {"ticker": "YEXT", "name": "Yext, Inc."},
    {"ticker": "YORW", "name": "York Water Co"},
    {"ticker": "YOU", "name": "Clear Secure, Inc."},
    {"ticker": "YSS", "name": "York Space Systems Inc."},
    {"ticker": "YSWY", "name": "Yesway, Inc."},
    {"ticker": "ZBIO", "name": "Zenas BioPharma, Inc."},
    {"ticker": "ZD", "name": "Ziff Davis, Inc."},
    {"ticker": "ZENA", "name": "ZenaTech, Inc."},
    {"ticker": "ZETA", "name": "Zeta Global Holdings Corp."},
    {"ticker": "ZGN", "name": "Ermenegildo Zegna N.V."},
    {"ticker": "ZIP", "name": "Ziprecruiter, Inc."},
    {"ticker": "ZNTL", "name": "Zentalis Pharmaceuticals, Inc."},
    {"ticker": "ZSQR", "name": "Z Squared Inc."},
    {"ticker": "ZUMZ", "name": "Zumiez Inc"},
    {"ticker": "ZURA", "name": "Zura Bio Ltd"},
    {"ticker": "ZVRA", "name": "Zevra Therapeutics, Inc."},
    {"ticker": "ZWS", "name": "Zurn Elkay Water Solutions Corp"},
    {"ticker": "ZYME", "name": "Zymeworks Inc."},
]

_COMPANIES_HORS_EUROSTOXX50 = (
    [{**c, "index": "CAC40"} for c in CAC40_COMPANIES]
    + [{**c, "index": "DAX"} for c in DAX_COMPANIES]
    + [{**c, "index": "NASDAQ"} for c in NASDAQ_COMPANIES]
    + [{**c, "index": "DOW"} for c in DOW_COMPANIES]
    + [{**c, "index": "FTSE"} for c in FTSE_COMPANIES]
    + [{**c, "index": "SMI"} for c in SMI_COMPANIES]
    + [{**c, "index": "IBEX35"} for c in IBEX35_COMPANIES]
    + [{**c, "index": "FTSEMIB"} for c in FTSEMIB_COMPANIES]
    + [{**c, "index": "NIKKEI225"} for c in NIKKEI225_COMPANIES]
    + [{**c, "index": "HANGSENG"} for c in HANGSENG_COMPANIES]
)


def _ajoute_indice(entrees: list[dict], indice: str, composantes: list[dict]) -> list[dict]:
    """Ajoute un indice à la liste des entreprises sans dupliquer les tickers
    déjà présents : une entreprise qui appartient déjà à un autre indice
    garde son entrée d'origine et reçoit `indice` dans `also_indices`. Même
    convention qu'Alphabet (NASDAQ, also_indices=["DOW"]) et STMicro (FTSEMIB)."""
    positions = {c["ticker"]: i for i, c in enumerate(entrees)}
    sortie = list(entrees)
    for c in composantes:
        if c["ticker"] in positions:
            i = positions[c["ticker"]]
            deja = sortie[i].get("also_indices", [])
            sortie[i] = {**sortie[i], "also_indices": sorted(set(deja) | {indice})}
        else:
            sortie.append({**c, "index": indice})
    return sortie


COMPANIES = _ajoute_indice(
    _ajoute_indice(
        _ajoute_indice(_COMPANIES_HORS_EUROSTOXX50, "EUROSTOXX50", EUROSTOXX50_COMPANIES),
        "SBF120", SBF120_COMPANIES,
    ),
    "AEXALL", AEXALL_COMPANIES,
)
COMPANIES = _ajoute_indice(COMPANIES, "SP500", SP500_COMPANIES)
# Extension 2026-11-14 (marches hors Europe/Asie deja couverts) : premiere
# fois que ce pipeline suit des entreprises en CAD/AUD -- voir
# INDEX_CURRENCY/FX_TICKER_TO_USD/RISK_FREE_SERIES_BY_CURRENCY plus bas
# pour le cablage complet de ces deux nouvelles devises.
COMPANIES = _ajoute_indice(COMPANIES, "TSX60", TSX60_COMPANIES)
COMPANIES = _ajoute_indice(COMPANIES, "ASX200", ASX200_COMPANIES)
COMPANIES = _ajoute_indice(COMPANIES, "RUSSELL2000", RUSSELL2000_COMPANIES)
INDEX_NAMES = {
    "CAC40": "CAC 40", "DAX": "DAX", "NASDAQ": "Nasdaq 100", "DOW": "Dow Jones",
    "FTSE": "FTSE 100", "SMI": "SMI", "IBEX35": "IBEX 35", "FTSEMIB": "FTSE MIB",
    "NIKKEI225": "Nikkei 225", "HANGSENG": "Hang Seng", "EUROSTOXX50": "Euro Stoxx 50", "SBF120": "SBF 120", "AEXALL": "AEX All-Share", "SP500": "S&P 500",
    "TSX60": "S&P/TSX 60", "ASX200": "S&P/ASX 200", "RUSSELL2000": "Russell 2000",
    "ETF": "ETF",
}

# Devise native de chaque indice — CAC40/DAX publient en euros, le
# Nasdaq-100 et le Dow Jones en dollars. Consommé côté frontend
# (docs/index.html) pour afficher le bon symbole plutôt que de supposer
# € partout (bug de fond corrigé à l'occasion de l'ajout du Nasdaq, pas
# seulement étendu).
INDEX_CURRENCY = {
    "CAC40": "EUR", "DAX": "EUR", "NASDAQ": "USD", "DOW": "USD",
    "FTSE": "GBP", "SMI": "CHF", "IBEX35": "EUR", "FTSEMIB": "EUR",
    "NIKKEI225": "JPY", "HANGSENG": "HKD", "EUROSTOXX50": "EUR", "SBF120": "EUR", "AEXALL": "EUR", "SP500": "USD",
    "TSX60": "CAD", "ASX200": "AUD", "RUSSELL2000": "USD",
    "ETF": "EUR",
}

# Même mapping que CURRENCY_SYMBOL côté frontend (docs/index.html) — pour
# l'email (audit Minor #1, l'email affichait "€" en dur pour toutes les
# devises, ex. Nasdaq/Dow en USD). Un nouvel indice dans une devise
# inédite a donc une entrée à ajouter ici ET côté frontend.
CURRENCY_SYMBOL = {"EUR": "€", "USD": "$", "GBP": "£", "CHF": "CHF", "JPY": "¥", "HKD": "HK$", "CAD": "C$", "AUD": "A$"}

SECTOR_PROFILES = {
    "Utilities": "defensif",
    "Consumer Defensive": "defensif",
    "Healthcare": "defensif",
    "Real Estate": "defensif",
    "Industrials": "standard",
    "Communication Services": "standard",
    "Energy": "cyclique",
    "Basic Materials": "cyclique",
    "Consumer Cyclical": "cyclique",
    "Technology": "cyclique",
}

SECTOR_ADJUSTMENT = {"defensif": 1.3, "standard": 1.0, "cyclique": 0.7}

# Correction manuelle par ticker : certaines entreprises n'ont pas de
# "sector" renseigné du tout chez yfinance (info.get("sector") vaut None),
# ce qui les fait retomber sur le profil "standard" par défaut plutôt que
# leur vrai profil de risque — pas un secteur mal classé dans
# SECTOR_PROFILES, une vraie absence de donnée à la source. Complété au
# fil des cas rencontrés en production, pas une liste exhaustive à priori.
SECTOR_OVERRIDE_BY_TICKER = {
    "MT.AS": "Basic Materials",  # ArcelorMittal (sidérurgie, cyclique)
    "ML.PA": "Consumer Cyclical",  # Michelin (pneumatiques)
    "FISV": "Technology",  # Fiserv (paiements/logiciels financiers)
}

# Alias yfinance pour la récupération du cours (history()) uniquement —
# le ticker canonique reste la clé utilisée partout ailleurs (identité,
# indices.json, indices_history.json, portefeuille, URLs #indices/...) ;
# seul le symbole interrogé pour l'historique de prix est substitué.
# MT.PA (ArcelorMittal, cotation Paris) : constaté en production les
# 2026-09-18 et 2026-09-19, yfinance renvoie "possibly delisted; no price
# data found" pour ce ticker précis alors que financials/info/quarterly
# restent résolubles dessus (d'où un score quand même calculé, mais sans
# current_price ni rien qui en dépend : fair_value/entry_price/exit_price,
# écart MM200). MT.AS (cotation Amsterdam, même émetteur) renvoie un
# historique de prix valide — vérifié via yfinance en direct avant ce
# correctif, pas une supposition.
PRICE_HISTORY_TICKER_OVERRIDE = {
    "MT.PA": "MT.AS",
}

# Entreprises à double classe d'actions (ordinaires + préférence) dont le
# "sharesOutstanding" yfinance ne compte qu'une seule classe, alors que les
# données financières (résultat net, FCF...) couvrent l'entreprise entière
# — fausse toute valorisation par action calculée à la main (repéré via
# Volkswagen : juste valeur DCF à 494€ pour un cours à 81€, soit ~2,4x le
# cours réel). Confirmé via un diagnostic dédié comparant cours ×
# sharesOutstanding à marketCap (Yahoo) sur les 79 entreprises du run :
# ces 5 tickers montrent un écart net (ratio 0,30-0,50 — P911.DE tombe
# quasiment pile sur 0,50, cohérent avec ses 455,5M actions ordinaires +
# 455,5M actions de préférence = 911M au total, connu publiquement), les
# 74 autres sont cohérentes à <0,01% près. Pour ces 5 précisément,
# marketCap/cours est fiable — remplace sharesOutstanding. Volontairement
# une liste explicite plutôt qu'une règle automatique pour toutes les
# entreprises : Stellantis (STLAP.PA) montre l'écart inverse au même
# diagnostic (c'est marketCap qui est l'outlier là, sharesOutstanding est
# juste), et Michelin (ML.PA) a un marketCap Yahoo carrément à zéro — une
# règle générale aurait dégradé ces deux-là au lieu de les corriger.
#
# Extension du 2026-09-24 (audit, constat C3) : même famille de bug pour
# les sociétés chinoises à double cotation A-shares/H-shares (Shanghai/
# Shenzhen + Hong Kong) — sharesOutstanding sur le ticker .HK ne compte
# que les actions H, alors que résultat net/capitaux propres couvrent la
# société entière (A+H). Chaque ticker ci-dessous revérifié
# individuellement (prix × sharesOutstanding vs marketCap réel, même
# méthode que ci-dessus) avant ajout — 2 tickers initialement suspectés
# par l'audit (1299.HK AIA, 1928.HK Sands China) ont été EXCLUS après
# vérification : leur ratio calculé était ~1.0 (aucun problème réel, pas
# des A+H — AIA n'avait que le problème de devise du constat C1, déjà
# corrigé séparément).
SHARES_OUTSTANDING_FROM_MARKET_CAP_TICKERS = {
    "VOW3.DE",  # Volkswagen
    "HEN3.DE",  # Henkel
    "MRK.DE",   # Merck KGaA
    "1398.HK",  # ICBC — ratio vérifié 0.24
    "3988.HK",  # Bank of China — ratio vérifié 0.26
    "2318.HK",  # Ping An Insurance — ratio vérifié 0.41
    "3968.HK",  # China Merchants Bank — ratio vérifié 0.18
    "2628.HK",  # China Life Insurance — ratio vérifié 0.26
    "0857.HK",  # PetroChina — ratio vérifié 0.12
    "0728.HK",  # China Telecom — ratio vérifié 0.15
    "1099.HK",  # Sinopharm Group — ratio vérifié 0.43
    "2600.HK",  # Aluminum Corporation of China (Chalco) — ratio vérifié 0.22
    "3993.HK",  # CMOC Group — ratio vérifié 0.18
    "3750.HK",  # Contemporary Amperex Technology (CATL) — ratio vérifié 0.05
    "0300.HK",  # Midea Group — ratio vérifié 0.09
    # S&P 500 (audit 2026-10-10) : jamais vérifié pour cet indice avant
    # — mécanisme confirmé identique à VOW3.DE (Yahoo calcule marketCap
    # sur le total de TOUTES les classes d'actions, mais sharesOutstanding
    # ne compte que celle du ticker interrogé), avec vérification croisée
    # SEC EDGAR (10-K/10-Q) pour chaque ticker avant ajout, pas seulement
    # le ratio yfinance seul.
    "GOOGL",  # Alphabet Class A — ratio vérifié 0.480, SEC 10-K FY2025 : total A+B+C 12 211M vs sharesOutstanding 5 867M (Class A seule)
    "GOOG",   # Alphabet Class C — ratio vérifié 0.452, même 10-K, sharesOutstanding 5 527M (Class C seule)
    "BRK-B",  # Berkshire Hathaway — ratio vérifié 0.658, 10-K : 1 438 223 actions A-équiv. (≈2,157Md en B-équiv.) vs sharesOutstanding 1,408Md (actions B réelles seules)
    "NWSA",   # News Corp Class A — ratio vérifié 0.667, impliedSharesOutstanding identique (538,8M) sur NWSA et NWS
    "NWS",    # News Corp Class B — ratio vérifié 0.333, idem
    "FOXA",   # Fox Corp Class A — ratio vérifié 0.478, impliedSharesOutstanding identique (421,7M) sur FOXA et FOX
    "FOX",    # Fox Corp Class B — ratio vérifié 0.522, idem
    "BF-B",   # Brown-Forman Class B — ratio vérifié 0.633, impliedSharesOutstanding ≈458,9M cohérent avec Class A+B connu (~459M)
    "LEN",    # Lennar Class A — ratio vérifié 0.874, impliedSharesOutstanding (237,9M) = LEN (207,9M) + LEN-B (30,0M)
    "EL",     # Estée Lauder — ratio vérifié 0.684, 10-Q oct. 2025 : Class A 234,8M + Class B 125,5M = 360,3M ≈ implied (362,3M)
    "RL",     # Ralph Lauren — ratio vérifié 0.633, 10-K mai 2025 : Class A 39,9M + Class B 21,9M = 61,8M ≈ implied (59,6M)
    "META",   # Meta Platforms — ratio vérifié 0.866, 10-Q 2025 : Class A ~2 187M + Class B ~343M = ~2 530M ≈ implied (2 548M)
    "PLTR",   # Palantir — ratio vérifié 0.957, ARS FY2025 : Class A+B+F = 2 391,2M ≈ implied (2 403M) ; Class F = voting trust Karp/Thiel/Cohen
    "WDAY",   # Workday — ratio vérifié 0.813, 10-K : Class A 215M + Class B 51M = 266M, cohérent avec implied actuel (241M)
    "DASH",   # DoorDash — ratio vérifié 0.944, 10-K FY2025 : Class A 409,7M + Class B 24,6M = 434,2M ≈ implied (433,3M)
    "COIN",   # Coinbase — ratio vérifié 0.844, 10-Q oct. 2025 : Class A 228,2M + Class B 41,5M = 269,7M ≈ implied (263,8M)
    "RDDT",   # Reddit — ratio vérifié 0.759, 10-Q avril 2025 : Class A 129,5M + Class B 55,0M = 184,5M, cohérent avec implied actuel (192,4M)
    "ABNB",   # Airbnb — ratio vérifié 0.701, 10-K confirme l'existence de Class B/C/H non cotées (seule Class A listée) ; confiance légèrement moindre, décompte exact de la Class B non retrouvé en externe
    "CVNA",   # Carvana — ratio vérifié 0.649, prospectus fév. 2025 : Class A 134,1M + Class B 79,1M (63%/37%), proportion cohérente avec le split implied actuel (65%/35%)
}

# Banques et assurances françaises (BNP Paribas, Société Générale, Crédit
# Agricole, AXA) et allemandes (Deutsche Bank, Commerzbank, Allianz,
# Munich Re) : yfinance n'expose ni EBITDA, ni (pour les banques) EBIT
# dans leurs comptes — vérifié via un diagnostic dédié pour les 4
# françaises ; les 4 allemandes n'ont pas été rediagnostiquées
# individuellement mais suivent le même modèle économique (établissement
# financier, pas d'EBITDA/EBIT comptable) — à surveiller au premier run
# réel plutôt qu'une certitude absolue comme pour les françaises. Ces
# notions n'ont de toute façon pas le même sens pour un établissement
# financier, dont le "chiffre d'affaires" est un produit net bancaire et
# non un résultat d'exploitation classique avec amortissements. Ces
# entreprises passent par extract_ratios_financial et les fonctions
# score_*_financiere (ROE, ratio de levier, conversion cash, P/E + P/B)
# plutôt que par la méthodologie standard — voir aussi le badge "Profil
# financier" côté frontend (docs/index.html), affiché pour que cette
# différence de méthodologie soit visible des utilisateurs.
FINANCIAL_SECTOR_TICKERS = {
    "BNP.PA", "GLE.PA", "ACA.PA", "CS.PA",
    "DBK.DE", "CBK.DE", "ALV.DE", "MUV2.DE", "HNR1.DE",
    # Dow Jones : banques/émetteurs de crédit/assureurs dont le compte de
    # résultat yfinance ne fournit pas d'EBITDA/EBIT exploitable (structure
    # bancaire "Net Interest Income"/"Interest Expense" pour AXP, structure
    # assurance "Policyholder Benefits"/"Loss Adjustment Expense" pour TRV
    # — trouvé en échec de production, pas anticipé à la construction
    # initiale du Dow). GS/JPM = banques classiques. Visa (V), également
    # dans le Dow, n'est PAS ajoutée : société de paiement (pas une banque
    # de dépôt/crédit), EBITDA/EBIT standard disponibles chez yfinance —
    # même choix que PayPal (PYPL) côté Nasdaq-100.
    "GS", "JPM", "AXP", "TRV",
    # FTSE 100 : banques de réseau/internationales et assureurs/réassureurs
    # qui souscrivent du risque, sourcés et confirmés dans
    # docs/superpowers/ftse100-research-report.md (§4). Volontairement
    # exclus : gestionnaires d'actifs, trusts d'investissement fermés,
    # opérateur de marché (LSEG, même traitement que Deutsche Börse/
    # Euronext) et courtier CFD (IG Group) — pas des banques/assureurs au
    # sens du projet. St. James's Place (STJ.L) est un cas limite signalé
    # par la recherche (produits enveloppés en polices d'assurance vie
    # mais métier économique = gestion de patrimoine) : laissé en
    # méthodologie standard, pas ajouté ici.
    "HSBA.L", "BARC.L", "LLOY.L", "NWG.L", "STAN.L", "INVP.L", "BGEO.L",
    "PRU.L", "LGEN.L", "AV.L", "MNG.L", "SDLF.L", "ADM.L", "BEZ.L", "HSX.L",
    # SMI : banque et assureurs/réassureurs qui souscrivent du risque —
    # Partners Group (PGHN.SW, gestionnaire d'actifs alternatifs) exclue,
    # même logique que les gestionnaires d'actifs déjà exclus côté FTSE.
    "UBSG.SW", "ZURN.SW", "SREN.SW", "SLHN.SW",
    # IBEX 35 : banques de réseau/investissement et assureur qui
    # souscrivent du risque. Exclues : Merlin Properties/Inmobiliaria
    # Colonial (foncières cotées), Cellnex Telecom (opérateur
    # d'infrastructures), Amadeus IT Group (GDS voyage) — même logique que
    # les foncières/opérateurs déjà exclus côté FTSE/DAX.
    "SAN.MC", "BBVA.MC", "CABK.MC", "SAB.MC", "BKT.MC", "UNI.MC", "MAP.MC",
    # FTSE MIB : banques de réseau/investissement et assureurs qui
    # souscrivent du risque. Poste Italiane (PST.MI) reste un cas limite
    # signalé (banque/assurance/logistique hybride) volontairement exclu,
    # pas tranché unilatéralement — même prudence que St. James's Place
    # (FTSE). Azimut Holding (gestionnaire d'actifs) et Nexi (opérateur de
    # paiement) exclus pour la même raison que les gestionnaires
    # d'actifs/opérateurs déjà exclus ailleurs.
    "ISP.MI", "UCG.MI", "BAMI.MI", "BPE.MI", "BMPS.MI", "MB.MI", "G.MI", "UNI.MI",
    # Nikkei 225 : banques (mégabanques + banques régionales/spécialisées)
    # et assureurs/réassureurs qui souscrivent du risque, classification
    # reprise directement de la catégorisation sectorielle officielle
    # Nikkei Indexes ("Banking"/"Insurance"). Nomura/Daiwa Securities
    # (courtiers, catégorie "Securities"), Japan Exchange Group (opérateur
    # de marché) et Orix (conglomérat financier diversifié, plus
    # d'activité assurance-vie depuis 2021) exclus — même logique que les
    # opérateurs/gestionnaires déjà exclus ailleurs. Credit Saison (crédit
    # à la consommation, pas de dépôts) laissée en méthodologie standard,
    # cas limite non tranché unilatéralement.
    "8306.T", "8316.T", "8411.T", "8308.T", "8309.T", "8331.T", "8354.T",
    "5831.T", "7186.T", "8304.T",  # banques
    "8766.T", "8725.T", "8630.T", "8750.T", "8795.T",  # assureurs
    # Hang Seng : banques de réseau/d'État chinoises et assureurs qui
    # souscrivent du risque, classification reprise de la catégorisation
    # officielle Hang Seng Indexes Company (sous-indice "Financials").
    # HKEX (opérateur de marché) exclu — même logique que LSEG/Deutsche
    # Börse/Euronext. CITIC Limited (conglomérat, classé "Energy,
    # Materials, Industrials and Conglomerates" par l'indice lui-même) et
    # Link REIT (société d'investissement immobilier) laissés en
    # méthodologie standard. HSBC déjà comptée côté FTSE (HSBA.L).
    "0939.HK", "1299.HK", "1398.HK", "3988.HK", "2318.HK", "2628.HK",
    "3968.HK", "2388.HK",
    # Nikkei 225 : reclassées après le premier run réel (2026-09-12) — pas
    # une décision de modèle économique comme pour le reste du fichier,
    # mais un constat empirique : Nomura/Daiwa Securities (courtiers/
    # banques d'investissement, initialement laissées en méthodologie
    # standard, cf. rapport de recherche) et Orix (conglomérat financier
    # diversifié, également laissé en standard) n'ont en réalité AUCUNE
    # ligne EBITDA ni EBIT chez yfinance — même trou de données que les
    # banques de dépôt classiques, donc même traitement nécessaire pour
    # produire un score au lieu d'échouer. Japan Post Holdings idem (sa
    # banque/assurance filiales dominent son bilan consolidé).
    "8604.T", "8601.T", "8591.T", "6178.T",
    # FTSE MIB : FinecoBank (FBK.MI) et Banca Mediolanum (BMED.MI),
    # reclassées le 2026-09-13 après vérification directe de leurs
    # comptes réels (analyse Opus en production) — ce sont bien des
    # groupes bancaires classiques (marge nette, ROE, dépôts/encours),
    # pas des cas limites courtage/distribution comme le texte du bloc
    # FTSE MIB ci-dessus le supposait initialement. Poste Italiane reste
    # exclue, cas différent (logistique + banque/assurance en parallèle,
    # pas tranché). Audit ayant motivé ce changement : les 2 tickers
    # avaient un score Rentabilité/Structure/Cash artificiellement
    # extrême (méthodologie standard appliquée à des comptes bancaires
    # sans EBITDA/EBIT), voir project_indices_cac40 (mémoire) pour le
    # détail complet de l'investigation.
    "FBK.MI", "BMED.MI",
    # S&P 500 (constat 2026-10-10) : cet audit n'avait jamais été fait
    # spécifiquement pour cet indice — seuls GS/JPM/AXP/TRV y figuraient
    # par recoupement avec le Dow Jones. Bank of America (BAC) découverte
    # dégradée à "Donnée indisponible" sur 4 facteurs/7 (méthodologie
    # standard appliquée à une banque) a motivé un audit complet des ~500
    # valeurs. Chaque ticker ci-dessous vérifié individuellement via
    # yf.Ticker(ticker).financials.index (même test que get_row) : ni
    # "EBITDA" ni "EBIT" présent. Banques de dépôt/crédit/investissement
    # et custodians :
    "BAC", "C", "WFC", "USB", "PNC", "TFC", "MTB", "FITB", "HBAN", "RF",
    "KEY", "CFG", "BNY", "STT", "NTRS", "MS",
    # Émetteurs de crédit, même catégorie qu'AXP déjà présent :
    "COF", "SYF",
    # Courtiers reclassés sur constat empirique (même précédent que
    # Nomura/Daiwa au Nikkei 225) : bilan désormais dominé par une
    # activité bancaire (Schwab Bank pour SCHW, banque d'investissement
    # pour RJF), pas d'EBITDA/EBIT exploitable contrairement à
    # Interactive Brokers (IBKR) ou Robinhood (HOOD), vérifiés et exclus :
    "SCHW", "RJF",
    # Assurance vie/retraite — seuls assureurs S&P 500 sans EBIT/EBITDA
    # exploitable ; la quasi-totalité des autres assureurs/réassureurs
    # américains (AFL, ALL, AIG, CB, MET, PGR, WRB, GL, ERIE, AMP,
    # BRK-B, L...) ONT une ligne EBIT exploitable chez yfinance,
    # contrairement à AXA/Allianz/Munich Re/Hannover Rück — vérifiés et
    # volontairement laissés en méthodologie standard, à ne pas ajouter
    # sans nouvelle vérification directe :
    "PFG", "PRU",
    # TSX 60 : les 6 grandes banques canadiennes + assureurs qui
    # souscrivent du risque + Power Corporation (holding financier qui
    # consolide Great-West Lifeco/IGM). Brookfield (BAM.TO/BN.TO,
    # gestionnaires d'actifs) volontairement exclus -- même précédent que
    # BlackRock/Blackstone/KKR côté S&P 500, aucun des trois n'est ici.
    "BMO.TO", "BNS.TO", "CM.TO", "NA.TO", "RY.TO", "TD.TO",
    "FFH.TO", "IFC.TO", "MFC.TO", "SLF.TO", "POW.TO",
    # ASX 200 : banques et assureurs qui souscrivent du risque. Exclus :
    # ASX.AX (opérateur de marché, même traitement que Deutsche Börse/
    # Euronext), AUB.AX/SDF.AX (courtiers d'assurance, pas porteurs de
    # risque), PPT.AX/MFG.AX/PNI.AX/GQG.AX/HUB.AX/NWL.AX (gestionnaires
    # d'actifs/plateformes, même exclusion que FTSE/SMI), CPU.AX (registre
    # d'actionnaires, pas financier au sens bancaire).
    "ANZ.AX", "BEN.AX", "BFL.AX", "BOQ.AX", "CBA.AX", "CGF.AX",
    "IAG.AX", "MPL.AX", "MQG.AX", "NAB.AX", "NHF.AX", "QBE.AX", "SUN.AX", "WBC.AX",
}

# Sous-classification de FINANCIAL_SECTOR_TICKERS pour le recalibrage par
# profil (voir _score_profile_key / recalibrate_scores_by_profile) --
# incident du 2026-10-29 (assistant IA) : comparer une banque de depot a
# TOUT le secteur financier (assureurs, reassureurs...) la fait ressortir
# "Fragile"/"Tres fragile" alors que son activite est structurellement
# moins rentable en capitaux propres qu'une assurance, pas forcement
# plus fragile. Derivee directement des commentaires deja presents dans
# FINANCIAL_SECTOR_TICKERS ci-dessus (classification deja faite lors de
# sa construction, jamais formalisee en donnee jusqu'ici) -- jamais
# retranscrite a l'aveugle : chaque ticker verifie contre son commentaire
# d'origine (ex. UNI.MC = Unicaja Banco = banque, a ne pas confondre avec
# UNI.MI = Unipol = assureur, malgre le prefixe identique).
#
# Un ticker de FINANCIAL_SECTOR_TICKERS absent des deux ensembles
# ci-dessous (AXP, COF, SYF, SCHW, RJF, 8604.T, 8601.T, 8591.T, 6178.T --
# emetteurs de credit et courtiers/conglomerats reclasses pour des
# raisons de DONNEES yfinance, pas par similitude de modele economique,
# voir leurs commentaires respectifs ci-dessus) retombe sur le pool
# "financial_autre", sous le seuil SCORE_RECALIBRATION_MIN_POOL_SIZE :
# meme repli (score brut, score_recalibrated=False) que le profil
# "trust" aujourd'hui -- pas un oubli, un choix assume plutot que de les
# forcer dans un pool banque/assurance auquel ils ne ressemblent pas
# vraiment.
FINANCIAL_BANK_TICKERS = {
    "BNP.PA", "GLE.PA", "ACA.PA",
    "DBK.DE", "CBK.DE",
    "GS", "JPM",
    "HSBA.L", "BARC.L", "LLOY.L", "NWG.L", "STAN.L", "INVP.L", "BGEO.L",
    "UBSG.SW",
    "SAN.MC", "BBVA.MC", "CABK.MC", "SAB.MC", "BKT.MC", "UNI.MC",
    "ISP.MI", "UCG.MI", "BAMI.MI", "BPE.MI", "BMPS.MI", "MB.MI", "FBK.MI", "BMED.MI",
    "8306.T", "8316.T", "8411.T", "8308.T", "8309.T", "8331.T", "8354.T",
    "5831.T", "7186.T", "8304.T",
    "0939.HK", "1398.HK", "3988.HK", "3968.HK", "2388.HK",
    "BAC", "C", "WFC", "USB", "PNC", "TFC", "MTB", "FITB", "HBAN", "RF",
    "KEY", "CFG", "BNY", "STT", "NTRS", "MS",
}

FINANCIAL_INSURER_TICKERS = {
    "CS.PA",
    "ALV.DE", "MUV2.DE", "HNR1.DE",
    "TRV",
    "PRU.L", "LGEN.L", "AV.L", "MNG.L", "SDLF.L", "ADM.L", "BEZ.L", "HSX.L",
    "ZURN.SW", "SREN.SW", "SLHN.SW",
    "MAP.MC",
    "G.MI", "UNI.MI",
    "8766.T", "8725.T", "8630.T", "8750.T", "8795.T",
    "1299.HK", "2628.HK", "2318.HK",
    "PFG", "PRU",
}


# Trusts d'investissement fermés / gestionnaires d'actifs alternatifs sans
# ligne EBITDA/EBIT exploitable chez yfinance, mais avec une raison
# d'affaires différente d'une banque (pas de dépôts/crédits) : la "valeur"
# de l'entreprise est son actif net (portefeuille de participations/actifs),
# pas un résultat d'exploitation. Profil ajouté le 2026-09-13 après une
# session de brainstorming dédiée (voir project_indices_cac40, mémoire) —
# décote/prime sur la NAV (proxy : P/B calculé par extract_ratios_financial,
# comparé à 1.0) plutôt que ROCE/dette nette-EBITDA. Hétérogène par
# construction : 3i Group/Alliance Witan/F&C Investment Trust/Pershing
# Square Holdings/Polar Capital Technology Trust/Scottish Mortgage sont de
# purs trusts fermés (portefeuille détenu, pas d'activité opérationnelle) ;
# Aberdeen Group et ICG sont en réalité des gestionnaires d'actifs (revenus
# de commissions réels) ; Tritax Big Box est une foncière (loyers). Un seul
# profil leur est appliqué à tous par pragmatisme (décision utilisateur
# explicite), imparfait pour ces 3 derniers mais très supérieur au score
# arbitrairement extrême de la méthodologie standard qu'ils recevaient
# avant. Alliance Witan (ALW.L) n'a même pas de P/B exploitable chez
# yfinance (vérifié via un diagnostic dédié) — dégrade vers le repli neutre
# de score_valorisation_trust comme toute autre donnée manquante.
TRUST_TICKERS = {
    "III.L", "ABDN.L", "ALW.L", "FCIT.L", "ICG.L",
    "PSH.L", "PCT.L", "SMT.L", "BBOX.L",
}


@dataclass
class FactorResult:
    name: str
    score: float          # -10 à +10
    weight: float
    raw_value: str


def sector_risk_profile(sector: str | None) -> str:
    """Renvoie 'defensif' / 'standard' / 'cyclique' pour un secteur
    yfinance donné, 'standard' par défaut si secteur inconnu ou absent."""
    return SECTOR_PROFILES.get(sector, "standard")


def _clamp(value: float, low: float = -10.0, high: float = 10.0) -> float:
    return max(low, min(high, value))


def _is_missing(value) -> bool:
    """True si une valeur numérique issue de yfinance est absente ou NaN —
    yfinance ne garantit pas que chaque poste soit renseigné pour les 5
    années demandées."""
    try:
        return math.isnan(value)
    except TypeError:
        return value is None


def _safe_value(series, col):
    """Valeur de `series` à la date `col`, ou NaN si cette date est absente
    de son index. Les 3 relevés annuels yfinance (financials/balance_sheet/
    cashflow) n'ont pas toujours exactement les mêmes colonnes de dates
    pour une entreprise donnée (observé en production sur SAN.PA/BN.PA :
    `financials` remonte à 2021-12-31 mais `balance_sheet`/`cashflow` non)
    — indexer par une date qui vient d'un autre relevé (`years_cols`,
    dérivé de `financials.columns`) lève sinon `KeyError` plutôt que de
    dégrader vers une valeur manquante comme le reste de ce pipeline."""
    return series[col] if col in series.index else float("nan")


ROCE_SPREAD_SCALE = 15.0  # points d'écart ROCE/ROE - coût du capital pour un
                           # score plein (audit Minor #6) -- calibré sur la
                           # distribution réelle des écarts observés en
                           # production le 2026-09-24 (p90 ≈ 22 points) :
                           # l'ancienne valeur (5.0) saturait à ±10 pour 52%
                           # des sociétés standard et 51% des financières,
                           # perdant toute capacité à différencier la
                           # majorité des sociétés entre "un peu" et
                           # "beaucoup" au-dessus/en-dessous de leur coût du
                           # capital. Partagée entre score_rentabilite (ROCE,
                           # profil standard) et score_rentabilite_financiere
                           # (ROE, profils financier/trust).


def score_rentabilite(
    roce: float, roe: float, cost_of_capital: float, *, data_available: bool = True,
) -> FactorResult:
    """
    ROCE = rentabilité économique après IS (Résultat d'exploitation après
    IS / Actif économique). Le signal principal est l'écart entre le ROCE
    et le coût du capital (proxy simplifié) : au-dessus, l'entreprise crée
    de la valeur ; en dessous, elle en détruit. Le ROE est affiché à titre
    informatif (permet de repérer si la rentabilité des capitaux propres
    provient surtout de l'effet de levier plutôt que de la performance
    opérationnelle), sans peser directement sur le score.

    `data_available=False` (trouvé en audit 2026-09-13, ex. 3i Group,
    Scottish Mortgage, Nintendo, Tencent...) : yfinance ne fournit aucune
    ligne EBIT exploitable pour ces entreprises, et `roce` reçu vaut alors
    0.0 par convention côté extract_ratios — sans ce garde, un ROCE
    "manquant" de 0% face à un vrai coût du capital positif se traduisait
    par un score NÉGATIF (donnée absente lue comme mauvaise performance)
    plutôt qu'une absence d'opinion.
    """
    if not data_available:
        return FactorResult(
            "Rentabilité / création de valeur", 0.0, WEIGHTS["rentabilite"],
            "Donnée indisponible (pas de ligne EBIT exploitable chez la source de données)",
        )
    spread = roce - cost_of_capital
    score = _clamp((spread / ROCE_SPREAD_SCALE) * 10)
    return FactorResult(
        "Rentabilité / création de valeur",
        score,
        WEIGHTS["rentabilite"],
        f"ROCE {roce:.1f}% vs coût du capital {cost_of_capital:.1f}% "
        f"(ROE {roe:.1f}%)",
    )


NET_DEBT_EBITDA_COMFORTABLE = 3.0   # seuil Standard, ajusté par profil sectoriel
NET_DEBT_EBITDA_RISKY = 5.5         # seuil Standard, ajusté par profil sectoriel
ICR_CRITICAL = 3.0                  # seuil Standard, ajusté par profil sectoriel
DEBT_INTEREST_RATE_PROXY = 3.0      # % taux d'intérêt proxy sur la dette totale
                                     # (frais financiers non fiablement isolés
                                     # chez ces entreprises) — utilisé pour l'ICR,
                                     # et pour le coût de la dette du WACC en
                                     # repli seulement quand implied_cost_of_debt
                                     # n'est pas calculable (audit I7, volet 1 —
                                     # avant ce correctif, repris tel quel pour
                                     # TOUTES les sociétés).
DEBT_INTEREST_RATE_FLOOR = 1.5      # % plancher du coût de la dette implicite
                                     # (audit I7, volet 1) — évite la distorsion
                                     # "financement captif" (ex. Toyota : Interest
                                     # Expense/Total Debt ~0.14%, dette de crédit
                                     # auto à très faible marge, pas le vrai coût
                                     # de la dette opérationnelle de l'entreprise ;
                                     # même angle mort déjà connu de DEBT_WEIGHT_CAP
                                     # ci-dessous, mais sur le TAUX plutôt que le POIDS).
DEBT_INTEREST_RATE_CEILING = 12.0   # % plafond du coût de la dette implicite —
                                     # évite qu'une donnée ponctuelle aberrante
                                     # (frais financiers exceptionnels un exercice
                                     # donné) ne produise un WACC déraisonnable.


def _compute_implied_cost_of_debt(interest_expense_latest: float, total_debt_latest: float) -> float | None:
    """|Interest Expense| / Total Debt de l'exercice le plus récent, en %,
    borné entre DEBT_INTEREST_RATE_FLOOR et DEBT_INTEREST_RATE_CEILING
    (audit I7, volet 1). None si l'une des deux données manque/est NaN ou
    si total_debt_latest est nul/négatif — le repli sur
    DEBT_INTEREST_RATE_PROXY se fait chez l'appelant (estimate_wacc), pas
    ici, même convention que estimate_wacc lui-même vis-à-vis de
    COST_OF_CAPITAL_PROXY."""
    if (
        _is_missing(interest_expense_latest) or _is_missing(total_debt_latest)
        or not total_debt_latest or total_debt_latest <= 0
    ):
        return None
    return _clamp(
        abs(interest_expense_latest) / total_debt_latest * 100,
        DEBT_INTEREST_RATE_FLOOR, DEBT_INTEREST_RATE_CEILING,
    )


def _score_leverage(ratio: float, comfortable: float, risky: float) -> float:
    """+10 à ratio nul, 0 au seuil confortable, -10 au seuil risqué et au-delà."""
    if ratio <= comfortable:
        return _clamp(10.0 - 10.0 * (ratio / comfortable))
    if ratio <= risky:
        return -10.0 * (ratio - comfortable) / (risky - comfortable)
    return -10.0


def _score_coverage(icr: float, critical: float) -> float:
    """-10 à ICR nul ou négatif, 0 au seuil critique, +10 au double du seuil critique."""
    if icr <= 0:
        return -10.0
    if icr <= critical:
        return -10.0 + 10.0 * (icr / critical)
    return _clamp(10.0 * (icr - critical) / critical, -10.0, 10.0)


def score_structure_financiere(
    net_debt_ebitda: float, icr: float, sector: str | None, *, data_available: bool = True,
) -> FactorResult:
    """
    Dette nette/EBITDA et couverture des intérêts (ICR = EBIT / frais
    financiers nets), seuils Vernimmen ajustés par profil de risque
    sectoriel : un même niveau d'endettement ne représente pas le même
    risque selon la stabilité des flux de trésorerie du secteur.

    `data_available=False` (audit 2026-09-13) : sans EBITDA/EBIT
    exploitable, `net_debt_ebitda` reçu vaut 0.0 par convention — lu tel
    quel, un endettement "manquant" donnait à tort le MEILLEUR score
    possible (+10.0, endettement nul) au lieu d'une absence de donnée.
    """
    if not data_available:
        return FactorResult(
            "Structure financière / solvabilité", 0.0, WEIGHTS["structure_financiere"],
            "Donnée indisponible (pas de ligne EBITDA/EBIT exploitable chez la source de données)",
        )
    profile = sector_risk_profile(sector)
    adjustment = SECTOR_ADJUSTMENT[profile]

    comfortable = NET_DEBT_EBITDA_COMFORTABLE * adjustment
    risky = NET_DEBT_EBITDA_RISKY * adjustment
    critical_icr = ICR_CRITICAL / adjustment

    leverage_score = _score_leverage(net_debt_ebitda, comfortable, risky)
    coverage_score = _score_coverage(icr, critical_icr)
    score = _clamp((leverage_score + coverage_score) / 2)

    return FactorResult(
        "Structure financière / solvabilité",
        score,
        WEIGHTS["structure_financiere"],
        f"Dette nette/EBITDA {net_debt_ebitda:.1f}x (seuil confort "
        f"{comfortable:.1f}x, profil {profile}) — ICR {icr:.1f}x",
    )


GROWTH_SCALE = 20.0          # % de CAGR moyen pour un score plein (était 10 : saturait à -10 dès -10 %/an)
GROWTH_DIVERGENCE_MARGIN = 5.0   # points d'écart CA/EBITDA tolérés avant pénalité
GROWTH_DIVERGENCE_PENALTY = 3.0


def score_croissance(cagr_ca: float, cagr_ebitda: float) -> FactorResult:
    """
    CAGR chiffre d'affaires et EBITDA sur 5 ans. Une croissance du CA non
    suivie par l'EBITDA signale une dégradation de la rentabilité -> pénalité.
    """
    base = _clamp(((cagr_ca + cagr_ebitda) / 2) / GROWTH_SCALE * 10)
    if cagr_ebitda < cagr_ca - GROWTH_DIVERGENCE_MARGIN:
        base = _clamp(base - GROWTH_DIVERGENCE_PENALTY)
    return FactorResult(
        "Croissance",
        base,
        WEIGHTS["croissance"],
        f"CAGR CA {cagr_ca:+.1f}%/an, CAGR EBITDA {cagr_ebitda:+.1f}%/an (CAGR lissé)",
    )


FCF_CONVERSION_NEUTRAL = 50.0   # % de conversion FCF/EBITDA jugé neutre
FCF_CONVERSION_SCALE = 5.0      # points de conversion % pour 1 point de score


def score_generation_cash(fcf_conversion: float, *, data_available: bool = True) -> FactorResult:
    """Conversion FCF/EBITDA (%) : au-dessus de 50%, la rentabilité comptable
    se traduit bien en cash réel ; en dessous, le BFR ou les capex absorbent
    l'essentiel de la génération de cash.

    `data_available=False` (audit 2026-09-13) : sans EBITDA exploitable,
    `fcf_conversion` reçu vaut 0.0 par convention — lu tel quel, ça
    donnait le PIRE score possible (-10.0, conversion nulle) au lieu
    d'une absence de donnée."""
    if not data_available:
        return FactorResult(
            "Génération de cash", 0.0, WEIGHTS["generation_cash"],
            "Donnée indisponible (pas de ligne EBITDA exploitable chez la source de données)",
        )
    score = _clamp((fcf_conversion - FCF_CONVERSION_NEUTRAL) / FCF_CONVERSION_SCALE)
    return FactorResult(
        "Génération de cash",
        score,
        WEIGHTS["generation_cash"],
        f"Conversion FCF/EBITDA {fcf_conversion:.0f}%",
    )


VALUATION_PREMIUM_SCALE = 3.0       # % d'écart au multiple historique pour 1 point de score
VALUATION_GROWTH_DAMPENING_CAGR = 5.0   # au-dessus de ce CAGR EBITDA, une prime est jugée justifiée
VALUATION_GROWTH_DAMPENING_FACTOR = 0.4  # atténuation de la pénalité si croissance forte
VALUATION_PENALTY_CAP = 5.0  # plafond de la pénalité de prime (méthodologie : pénalité modérée, pas -10)


def _premium_score(current: float, avg_5y: float, cagr_ebitda: float) -> float:
    """Décote vs moyenne 5 ans -> score positif (favorable) ; prime -> score
    négatif, mais atténué si la croissance de l'EBITDA justifie une prime.

    `current <= 0` (audit 2026-09-24, constat C4) : un multiple actuel
    négatif (P/E ou EV/EBITDA négatif, résultat net/EBITDA déficitaire)
    n'est pas une "décote" comparable à une moyenne 5 ans positive — le
    calcul `current / avg_5y` donne un ratio négatif, lu par la branche
    `premium_pct <= 0` comme une décote MAXIMALE (+10.0, "très bon
    marché") au lieu de signaler une société qui perd de l'argent. Cas
    réels : Anglo American (P/E -8.8x vs moyenne 15.9x -> +4.1 avant ce
    correctif), 19 des 38 sociétés à P/E négatif du panel. Neutre (0.0),
    même traitement que le garde `avg_5y == 0` déjà présent juste
    en dessous — pas de signal de valorisation exploitable ici, pas de
    pénalité inventée sans base claire non plus."""
    if avg_5y == 0 or current <= 0:
        return 0.0
    premium_pct = (current / avg_5y - 1.0) * 100
    if premium_pct <= 0:
        return _clamp(-premium_pct / VALUATION_PREMIUM_SCALE, 0.0, 10.0)
    dampening = (
        VALUATION_GROWTH_DAMPENING_FACTOR
        if cagr_ebitda >= VALUATION_GROWTH_DAMPENING_CAGR
        else 1.0
    )
    penalty = _clamp(premium_pct / VALUATION_PREMIUM_SCALE, 0.0, VALUATION_PENALTY_CAP) * dampening
    return -penalty


def score_valorisation(
    current_ev_ebitda: float, avg_ev_ebitda_5y: float,
    current_pe: float, avg_pe_5y: float,
    cagr_ebitda: float, *, data_available: bool = True,
) -> FactorResult:
    """Multiples EV/EBITDA et P/E actuels comparés à la moyenne 5 ans de
    l'entreprise elle-même (pas de comparaison à des pairs au v1). Une
    prime n'est pénalisée que modérément et seulement si elle n'est pas
    soutenue par la croissance de l'EBITDA (cf. Méthodologie section 5).

    `data_available=False` (audit 2026-09-13) : sans EBITDA/résultat net
    exploitable sur aucun exercice, les moyennes 5 ans valent 0.0 par
    convention — `_premium_score` retombait déjà sur 0.0 (neutre) par le
    garde `avg_5y == 0`, donc le SCORE n'était pas faussé ici (contrairement
    aux 3 facteurs ci-dessus), mais le texte affiché ("EV/EBITDA 0.0x...")
    donnait à tort l'impression d'une vraie donnée à 0. Garde ajouté pour
    l'honnêteté du message, pas pour corriger un score déjà correct."""
    if not data_available:
        return FactorResult(
            "Valorisation relative", 0.0, WEIGHTS["valorisation"],
            "Donnée indisponible (pas de ligne EBITDA/résultat net exploitable chez la source de données)",
        )
    ev_ebitda_score = _premium_score(current_ev_ebitda, avg_ev_ebitda_5y, cagr_ebitda)
    pe_score = _premium_score(current_pe, avg_pe_5y, cagr_ebitda)
    score = _clamp((ev_ebitda_score + pe_score) / 2)
    return FactorResult(
        "Valorisation relative",
        score,
        WEIGHTS["valorisation"],
        f"EV/EBITDA {current_ev_ebitda:.1f}x (moy. 5 ans {avg_ev_ebitda_5y:.1f}x) — "
        f"PER {current_pe:.1f}x (moy. 5 ans {avg_pe_5y:.1f}x)",
    )


# --- Variantes "profil financier" (banques, assurances) -------------------
#
# yfinance n'expose ni EBITDA, ni (pour les banques) EBIT dans les comptes
# de ces entreprises (vérifié via un diagnostic dédié sur BNP.PA/GLE.PA/
# ACA.PA/CS.PA, pas une lacune ponctuelle) — et ces notions n'ont de toute
# façon pas le même sens pour un établissement financier, dont le "chiffre
# d'affaires" est un produit net bancaire et non un résultat d'exploitation
# classique avec amortissements. Les 4 fonctions ci-dessous remplacent
# score_rentabilite / score_structure_financiere / score_generation_cash /
# score_valorisation pour les tickers de FINANCIAL_SECTOR_TICKERS, en
# réutilisant les indicateurs standards du secteur. Croissance, dynamique
# récente et actualité récente restent inchangées (indépendantes d'EBITDA).

def score_rentabilite_financiere(roe: float, cost_of_equity: float) -> FactorResult:
    """ROE (résultat net / capitaux propres) à la place du ROCE : pour un
    établissement financier, le levier fait partie intégrante du modèle
    économique plutôt qu'un effet à isoler. Comparé au coût des CAPITAUX
    PROPRES (Ke), pas au WACC (audit I4) : le ROE mesure un rendement pour
    les seuls actionnaires, le WACC mélange dette et capitaux propres et
    est structurellement inférieur au Ke (la dette, moins chère, tire la
    moyenne pondérée vers le bas) -- le comparer au WACC surestimait
    systématiquement la création de valeur pour l'actionnaire."""
    spread = roe - cost_of_equity
    score = _clamp((spread / ROCE_SPREAD_SCALE) * 10)
    return FactorResult(
        "Rentabilité / création de valeur",
        score,
        WEIGHTS["rentabilite"],
        f"ROE {roe:.1f}% vs coût des capitaux propres {cost_of_equity:.1f}% (profil financier)",
    )


LEVERAGE_RATIO_COMFORTABLE = 6.0   # % capitaux propres/actif total jugé confortable
LEVERAGE_RATIO_RISKY = 3.0         # % proche du minimum réglementaire indicatif (ratio
                                    # de levier Bâle III, 3%) — seuil de vigilance, pas
                                    # une lecture réglementaire précise (CET1 réel non
                                    # exposé par yfinance)


def _score_capital_ratio(ratio: float, comfortable: float, risky: float) -> float:
    """+10 au ratio confortable et au-delà, -10 au seuil risqué et en
    dessous, linéaire entre les deux — inverse de _score_leverage : ici,
    plus le ratio capitaux propres/actif est élevé, plus c'est solide."""
    if ratio <= risky:
        return -10.0
    if ratio >= comfortable:
        return 10.0
    return -10.0 + 20.0 * (ratio - risky) / (comfortable - risky)


def score_structure_financiere_bancaire(leverage_ratio: float) -> FactorResult:
    """Capitaux propres/actif total, l'indicateur de solidité standard
    pour une banque/assurance — remplace dette nette/EBITDA + ICR, qui
    supposent un EBITDA et des frais financiers isolables absents ici."""
    score = _score_capital_ratio(leverage_ratio, LEVERAGE_RATIO_COMFORTABLE, LEVERAGE_RATIO_RISKY)
    return FactorResult(
        "Structure financière / solvabilité",
        score,
        WEIGHTS["structure_financiere"],
        f"Capitaux propres/actif total {leverage_ratio:.1f}% (seuil confort "
        f"{LEVERAGE_RATIO_COMFORTABLE:.0f}%, vigilance sous {LEVERAGE_RATIO_RISKY:.0f}%) "
        f"— profil financier",
    )


def score_croissance_financiere(cagr_ca: float, cagr_net_income: float) -> FactorResult:
    """CAGR chiffre d'affaires et résultat net (remplace CAGR EBITDA,
    indisponible) — réutilise le calcul de score_croissance tel quel, seul
    le libellé change."""
    base = score_croissance(cagr_ca, cagr_net_income)
    return FactorResult(
        base.name, base.score, base.weight,
        f"CAGR CA {cagr_ca:+.1f}%/an, CAGR résultat net {cagr_net_income:+.1f}%/an "
        f"(CAGR lissé, profil financier)",
    )


CASH_CONVERSION_FINANCIAL_NEUTRAL = 80.0   # % OCF/résultat net jugé neutre
CASH_CONVERSION_FINANCIAL_SCALE = 40.0     # échelle volontairement large (voir docstring)


def score_generation_cash_financiere(cash_conversion: float) -> FactorResult:
    """Flux de trésorerie opérationnel / résultat net (%), en repli du
    FCF/EBITDA (EBITDA indisponible). Échelle nettement plus large que la
    version standard (40 points contre 5) : l'OCF d'une banque encaisse
    les variations d'encours de crédits/dépôts, bien plus volatiles d'un
    exercice à l'autre que pour une entreprise non financière — signal à
    interpréter avec prudence, pondération inchangée (12%) mais amplitude
    de score volontairement amortie."""
    score = _clamp((cash_conversion - CASH_CONVERSION_FINANCIAL_NEUTRAL) / CASH_CONVERSION_FINANCIAL_SCALE)
    return FactorResult(
        "Génération de cash",
        score,
        WEIGHTS["generation_cash"],
        f"OCF/résultat net {cash_conversion:.0f}% (profil financier, signal volatil)",
    )


def score_valorisation_financiere(
    current_pe: float, avg_pe_5y: float,
    current_pb: float, avg_pb_5y: float,
    cagr_net_income: float,
) -> FactorResult:
    """P/E et P/B (Price/Book, standard pour valoriser une banque/
    assurance) comparés à leur moyenne 5 ans — remplace EV/EBITDA
    (indisponible) par P/B, garde P/E."""
    pe_score = _premium_score(current_pe, avg_pe_5y, cagr_net_income)
    pb_score = _premium_score(current_pb, avg_pb_5y, cagr_net_income)
    score = _clamp((pe_score + pb_score) / 2)
    return FactorResult(
        "Valorisation relative",
        score,
        WEIGHTS["valorisation"],
        f"PER {current_pe:.1f}x (moy. 5 ans {avg_pe_5y:.1f}x) — "
        f"P/B {current_pb:.1f}x (moy. 5 ans {avg_pb_5y:.1f}x) — profil financier",
    )


# --- Variante "profil trust d'investissement" -----------------------------
#
# Voir TRUST_TICKERS pour le contexte complet. Rentabilité et Croissance
# réutilisent telles quelles score_rentabilite_financiere/
# score_croissance_financiere (mêmes formules, ROE/CAGR résultat net déjà
# disponibles pour ces entreprises) — seuls Structure/Cash/Valorisation ont
# besoin d'une logique dédiée.

NET_DEBT_EQUITY_COMFORTABLE_TRUST = 10.0   # % dette nette/capitaux propres jugé confortable
NET_DEBT_EQUITY_RISKY_TRUST = 40.0         # % à partir duquel le gearing est jugé élevé


def score_structure_financiere_trust(net_debt: float, equity: float) -> FactorResult:
    """Dette nette / capitaux propres (gearing), remplace dette nette/EBITDA
    + ICR (EBITDA/EBIT indisponibles). Seuils bien plus bas que la
    méthodologie standard (10%/40% contre 3.0x/5.5x d'EBITDA) : un trust
    fermé est structurellement très peu endetté (pas de dépôts/crédits ni
    de dette d'exploitation), donc un même niveau de gearing y est jugé
    "confortable" à un seuil bien inférieur à celui d'une entreprise
    industrielle — un gearing de 30-40% (courant pour une foncière comme
    Tritax Big Box) y est déjà considéré élevé, alors qu'il serait neutre
    en méthodologie standard rapportée à l'EBITDA."""
    # Neutre (pas gearing=0.0 traité comme "endettement nul" -> +10.0) quand
    # equity manque — même piège que le fix _cagr/roce du 2026-09-13 : une
    # donnée absente ne doit jamais se faire passer pour un vrai zéro.
    if not equity or _is_missing(equity) or _is_missing(net_debt):
        return FactorResult(
            "Structure financière / solvabilité", 0.0, WEIGHTS["structure_financiere"],
            "Donnée indisponible (capitaux propres non exploitables chez la source de données)",
        )
    gearing = (net_debt / equity) * 100
    score = _score_leverage(gearing, NET_DEBT_EQUITY_COMFORTABLE_TRUST, NET_DEBT_EQUITY_RISKY_TRUST)
    return FactorResult(
        "Structure financière / solvabilité",
        score,
        WEIGHTS["structure_financiere"],
        f"Dette nette/capitaux propres {gearing:.1f}% (seuil confort "
        f"{NET_DEBT_EQUITY_COMFORTABLE_TRUST:.0f}%, vigilance au-delà de "
        f"{NET_DEBT_EQUITY_RISKY_TRUST:.0f}%) — profil trust",
    )


def score_generation_cash_trust() -> FactorResult:
    """Toujours neutre : la trésorerie d'un trust fermé provient des
    cessions/arbitrages de portefeuille, pas d'un cycle d'exploitation — un
    proxy de conversion de cash n'aurait aucun sens économique ici (ce
    n'est pas une donnée manquante à combler, c'est un facteur qui ne
    s'applique structurellement pas à ce modèle d'affaires)."""
    return FactorResult(
        "Génération de cash", 0.0, WEIGHTS["generation_cash"],
        "Non applicable pour ce profil (trust d'investissement) — la "
        "génération de cash dépend des cessions de portefeuille, pas d'un "
        "cycle d'exploitation",
    )


def score_valorisation_trust(current_pb: float) -> FactorResult:
    """Décote/prime sur la NAV (proxy : P/B calculé par
    extract_ratios_financier à partir des capitaux propres réels, pas d'un
    champ NAV dédié — yfinance n'en expose pas pour les trusts cotés à
    Londres, vérifié par un diagnostic dédié le 2026-09-13). Comparaison à
    1.0 (parité avec la NAV), PAS à la moyenne 5 ans du P/B comme pour le
    profil financier standard — le signal recherché ici est "se négocie
    sous/sur sa valeur d'actif net aujourd'hui", la référence classique pour
    un trust fermé, pas "moins cher que d'habitude".

    (Un correctif local /100 a vécu ici brièvement le 2026-09-13, le temps
    de corriger la vraie cause racine — le mélange pence/livre des prix
    LSE, maintenant normalisé à la source dans fetch_company_financials.
    current_pb arrive donc déjà dans la bonne unité, plus besoin d'ajuster
    ici.)"""
    if not current_pb:
        return FactorResult(
            "Valorisation relative", 0.0, WEIGHTS["valorisation"],
            "Donnée indisponible (pas de P/B exploitable chez la source de données)",
        )
    premium_pct = (current_pb - 1.0) * 100
    score = _clamp(-premium_pct / VALUATION_PREMIUM_SCALE, -10.0, 10.0)
    return FactorResult(
        "Valorisation relative", score, WEIGHTS["valorisation"],
        f"P/B {current_pb:.2f}x vs NAV — "
        f"{'décote' if premium_pct < 0 else 'prime'} de {abs(premium_pct):.0f}% sur la NAV",
    )


PRICE_MOMENTUM_SCALE = 20.0    # % d'écart vs MM200 pour un score plein
QUARTERLY_ACCEL_SCALE = 10.0   # points d'écart de croissance pour un score plein


def score_dynamique_recente(
    ecart_pct_ma200: float | None,
    quarterly_yoy_growth_ca: float | None,
    cagr_ca: float,
) -> FactorResult:
    """Moyenne de 2 sous-signaux (chacun mis à l'échelle -10/+10
    indépendamment avant moyenne, car unités différentes) : tendance du
    cours vs MM200, et accélération du dernier trimestre publié vs la
    tendance 5 ans déjà calculée (cagr_ca). Si un sous-signal manque, la
    moyenne ne porte que sur celui disponible ; si aucun n'est
    disponible, score neutre 0.0."""
    sub_scores = []
    raw_parts = []
    if ecart_pct_ma200 is not None:
        sub_scores.append(_clamp(ecart_pct_ma200 / PRICE_MOMENTUM_SCALE * 10))
        raw_parts.append(f"Cours {ecart_pct_ma200:+.1f}% vs MM200")
    if quarterly_yoy_growth_ca is not None:
        acceleration = quarterly_yoy_growth_ca - cagr_ca
        sub_scores.append(_clamp(acceleration / QUARTERLY_ACCEL_SCALE * 10))
        raw_parts.append(
            f"CA dernier trim. {quarterly_yoy_growth_ca:+.1f}% vs an dernier "
            f"(tendance 5 ans {cagr_ca:+.1f}%)"
        )
    score = sum(sub_scores) / len(sub_scores) if sub_scores else 0.0
    raw_value = " — ".join(raw_parts) if raw_parts else "Données insuffisantes"
    return FactorResult("Dynamique récente", score, WEIGHTS["dynamique_recente"], raw_value)


NEWS_SENTIMENT_WINDOW_DAYS = 14

NEWS_IMPORTANCE_LEVELS = ("mineure", "notable", "majeure")
# Poids par niveau d'importance pour score_actualite_recente : une actu
# majeure très négative doit pouvoir faire basculer le facteur à elle
# seule, même entourée de plusieurs actus mineures neutres — une moyenne
# simple diluait ça (une actu ultra importante pesait pareil qu'une
# mention mineure). Valeurs de départ, à ajuster une fois de vrais
# exemples observés en production.
NEWS_IMPORTANCE_WEIGHTS = {"mineure": 1.0, "notable": 2.0, "majeure": 4.0}


def score_actualite_recente(news_items: list[dict]) -> FactorResult:
    """Moyenne pondérée du sentiment des actus datées de moins de 14
    jours — poids par importance (voir NEWS_IMPORTANCE_WEIGHTS), une actu
    majeure pèse jusqu'à 4x plus qu'une actu mineure plutôt qu'un poids
    égal qui la diluerait au milieu de plusieurs actus mineures neutres.
    Si toutes les actus sont "mineure" (poids 1.0 chacune), ça reproduit
    exactement l'ancienne moyenne simple. Mise à l'échelle -10/+10.
    Neutre (0.0) si aucune actu récente exploitable — ni erreur, ni
    biais optimiste/pessimiste par défaut."""
    # Comparaison en dates pures (pas datetime.now() brut) : une actu datée
    # pile à J-14 est à minuit (00:00:00) côté item_date, alors que
    # datetime.now() - 14j porte l'heure d'exécution courante — un run
    # après minuit excluait donc à tort les actus du jour pile J-14 (trouvé
    # en audit le 2026-09-13, 3 tickers concernés : FME.DE, 2269.T, 2382.HK).
    cutoff = (datetime.now() - timedelta(days=NEWS_SENTIMENT_WINDOW_DAYS)).date()
    recent = []
    for item in news_items:
        try:
            item_date = datetime.strptime(item["date"], "%Y-%m-%d")
        except (ValueError, TypeError, KeyError):
            continue
        if item_date.date() >= cutoff:
            recent.append(item)
    if not recent:
        return FactorResult(
            "Actualité récente", 0.0, WEIGHTS["actualite_recente"],
            "Aucune actualité récente exploitable",
        )
    weighted_sum = 0.0
    total_weight = 0.0
    for item in recent:
        weight = NEWS_IMPORTANCE_WEIGHTS.get(item.get("importance", "mineure"), 1.0)
        weighted_sum += item.get("sentiment", 0) * weight
        total_weight += weight
    avg_sentiment = weighted_sum / total_weight if total_weight else 0.0
    score = _clamp(avg_sentiment * 10)
    majeure_count = sum(1 for item in recent if item.get("importance") == "majeure")
    majeure_note = f", dont {majeure_count} majeure(s)" if majeure_count else ""
    return FactorResult(
        "Actualité récente", score, WEIGHTS["actualite_recente"],
        f"Ton moyen pondéré des {len(recent)} actualités récentes : {avg_sentiment:+.2f}{majeure_note}",
    )


def compute_composite(factors: list[FactorResult]) -> float:
    weighted_sum = sum(f.score * f.weight for f in factors)
    return round(weighted_sum * 10, 1)


def interpret(composite: float) -> str:
    if composite > 60:
        return "Profil fondamental très solide"   # top ~20% (score recalibré)
    if composite > 20:
        return "Solide"                            # ~20%
    if composite > -20:
        return "Neutre"                             # ~20%, autour de la médiane
    if composite > -60:
        return "Fragile"                            # ~20%
    return "Très fragile"                            # ~20%


SCORE_RECALIBRATION_MIN_POOL_SIZE = 20  # voir docs/superpowers/specs/2026-09-24-score-recalibration-design.md


def compute_percentile_rank(value: float, pool: list[float]) -> float:
    """Rang percentile de `value` au sein de `pool` (méthode du rang moyen
    — gère les ex æquo sans biaiser vers le haut ou le bas). `pool` doit
    contenir `value` lui-même (le score de la société fait partie de son
    propre pool de comparaison). Renvoie une valeur entre 0 et 100."""
    n = len(pool)
    lower = sum(1 for v in pool if v < value)
    equal = sum(1 for v in pool if v == value)
    return 100 * (lower + 0.5 * equal) / n


def _score_profile_key(company: dict) -> str:
    if company.get("is_trust"):
        return "trust"
    if company.get("is_financial"):
        ticker = company.get("ticker")
        if ticker in FINANCIAL_BANK_TICKERS:
            return "financial_banque"
        if ticker in FINANCIAL_INSURER_TICKERS:
            return "financial_assurance"
        return "financial_autre"
    return "standard"


def recalibrate_scores_by_profile(companies: list[dict]) -> None:
    """Mute company["score"], company["interpretation"] et
    company["score_recalibrated"] en place pour chaque société dont le
    profil a un pool >= SCORE_RECALIBRATION_MIN_POOL_SIZE. Une société
    dans un profil au pool trop petit (ex: trust aujourd'hui, 9 sociétés
    -- une liste curée qui n'a structurellement aucune raison d'atteindre
    le seuil un jour, pas une situation temporaire) garde son score brut
    déjà calculé par build_company_entry et score_recalibrated=False —
    repli assumé, pas un oubli (voir spec). Ce booléen (audit I3) permet
    de distinguer un score percentile (échelle uniforme par construction)
    d'un score brut (échelle propre au profil, pas comparable en l'état)
    sans avoir à redériver la taille du pool à la lecture."""
    pools: dict[str, list[float]] = {}
    for c in companies:
        pools.setdefault(_score_profile_key(c), []).append(c["score"])

    for c in companies:
        key = _score_profile_key(c)
        pool = pools[key]
        if len(pool) < SCORE_RECALIBRATION_MIN_POOL_SIZE:
            continue  # repli : score brut déjà en place, on ne touche à rien
        percentile = compute_percentile_rank(c["score"], pool)
        new_score = round((percentile - 50) * 2, 1)
        c["score"] = new_score
        c["interpretation"] = interpret(new_score)
        c["score_recalibrated"] = True


def get_row(df, *aliases):
    """Renvoie la première ligne du DataFrame dont le libellé correspond à
    l'un des alias fournis. Les libellés de lignes yfinance varient parfois
    d'une entreprise à l'autre (ex: 'Total Debt' absent chez certaines) —
    d'où la liste d'alias plutôt qu'un seul nom fixe."""
    for alias in aliases:
        if alias in df.index:
            return df.loc[alias]
    raise KeyError(
        f"Aucune des lignes {aliases} trouvée (lignes disponibles : {list(df.index)})"
    )


def _try_get_row(df, *aliases):
    """Comme get_row, mais renvoie None au lieu de lever KeyError si aucun
    alias ne correspond — pour une ligne réellement optionnelle (EBITDA/
    EBIT chez un établissement financier, où la notion n'existe pas),
    à distinguer d'une ligne attendue mais manquante par accident."""
    try:
        return get_row(df, *aliases)
    except KeyError:
        return None


def _get_row_or_nan(df, *aliases):
    """Comme _try_get_row, mais renvoie une ligne entièrement NaN (alignée
    sur les colonnes de df) plutôt que None quand aucun alias ne
    correspond — pour une ligne consommée ensuite via l'indexation
    [col]/_safe_value(...), qui suppose un objet indexable comme une
    vraie ligne yfinance plutôt qu'un None à gérer à chaque site d'appel.
    Cas rencontré en production : E.ON (EOAN.DE) n'a aucune ligne "Total
    Debt" ni aucun équivalent (ni "Long Term Debt", ni "Current Debt") —
    un vrai trou de données, pas un alias manquant à ajouter."""
    row = _try_get_row(df, *aliases)
    if row is not None:
        return row
    return pd.Series(float("nan"), index=df.columns)


def _cagr(first_value: float, last_value: float, years: int) -> float:
    """CAGR en % entre la valeur la plus ancienne et la plus récente.

    Renvoie 0.0 (neutre) si une valeur est manquante (NaN) — yfinance ne
    fournit pas toujours 5 années pleines pour chaque poste — plutôt que de
    laisser un NaN se propager jusqu'à _clamp, qui le traiterait comme un
    score maximal (+10) au lieu d'une absence de donnée.

    Renvoie aussi 0.0 quand `last_value` est négative (ex. EBITDA passé
    positif devenu négatif, constaté en production pour Boeing, Stellantis,
    Renault, Porsche SE...) : `first_value > 0` seul ne suffit pas à garantir
    un taux de croissance géométrique réel, car (last_value / first_value)
    élevé à une puissance fractionnaire (1/years) n'est défini que pour un
    ratio positif ou nul. Avant ce garde, ce cas produisait un NaN
    silencieux (numpy renvoie NaN + RuntimeWarning plutôt que de lever) qui
    échappait au garde ci-dessus et atteignait bien _clamp — lui attribuant
    +10.0 (meilleur score possible) au lieu d'une absence de donnée, soit
    une inversion complète du signe pour des entreprises en réelle
    difficulté. Trouvé lors de l'audit du 2026-09-13 (13 tickers concernés,
    tous avec un score Croissance à +10.0 exactement)."""
    if (
        years <= 0 or _is_missing(first_value) or _is_missing(last_value)
        or first_value <= 0 or last_value < 0
    ):
        return 0.0
    return ((last_value / first_value) ** (1 / years) - 1) * 100


def _window_average(row, cols: list) -> float:
    """Moyenne d'une ligne yfinance sur un sous-ensemble de colonnes
    (années), en ignorant les valeurs manquantes (NaN)."""
    values = [row[c] for c in cols if not _is_missing(row[c])]
    return sum(values) / len(values) if values else float("nan")


# Badge "Investisseur défensif" (Benjamin Graham, L'investisseur
# intelligent) — voir docs/superpowers/specs/2026-09-23-graham-defensive-investor-design.md.
# Conseillé par des professionnels de la finance consultés par
# l'utilisateur. N'affecte ni le score composite ni le déclenchement
# des alertes (badge purement informatif, même philosophie que le
# badge de phase Weinstein).
GRAHAM_DIVIDEND_STREAK_MIN_YEARS = 10
GRAHAM_CURRENT_RATIO_MIN = 2.0
GRAHAM_EARNINGS_GROWTH_CAGR_MIN_PCT = 2.9  # ≈ (1.33)^(1/10) - 1, annualisé (Graham : +33% sur 10 ans)
GRAHAM_PE_MAX = 15.0
GRAHAM_NUMBER_MAX = 22.5  # P/E x P/B


def compute_dividend_streak_years(dividends: pd.Series, today: "date | None" = None) -> int:
    """Nombre d'années consécutives avec au moins un versement de
    dividende, en remontant depuis l'année en cours. Tolère que le
    dividende de l'année en cours ne soit pas encore tombé : démarre le
    décompte à l'année en cours SI elle a déjà un versement, sinon à
    l'année dernière — mais si NI l'année en cours NI l'année dernière
    n'ont de versement, le streak est 0 (série considérée rompue), même
    s'il y a eu des versements par le passé. Un trou ancien avant le
    streak récent ne casse pas ce dernier (le décompte s'arrête dès la
    première année sans versement en remontant, peu importe ce qui se
    trouve plus loin). `today` injectable pour les tests — défaut :
    date du jour réelle."""
    today = today or date.today()
    years_paid = {d.year for d in dividends.index}
    start_year = today.year if today.year in years_paid else today.year - 1
    streak = 0
    year = start_year
    while year in years_paid:
        streak += 1
        year -= 1
    return streak


def _compute_no_loss_years(net_income: pd.Series, years_cols: list) -> bool:
    """True si `net_income` est positif sur TOUS les exercices exploitables
    de `years_cols` (aucune perte) — False si un seul exercice exploitable
    est négatif, ou si aucun exercice n'est exploitable (donnée manquante
    traitée comme un échec du critère, jamais comme une réussite
    silencieuse — même philosophie que les autres critères Graham de ce
    fichier, ex. valorisation_pe qui exige current_pe > 0 plutôt que de
    laisser passer une donnée à 0/manquante).

    `years_cols` est trié du plus récent au plus ancien — les exercices
    manquants en FIN de liste (les plus anciens) sont exclus du contrôle
    avant de l'appliquer (audit 2026-09-24, constat C6) : yfinance ne
    fournit quasiment jamais un 5e exercice annuel complet pour
    Net Income (vérifié en direct sur Apple, Coca-Cola, J&J, LVMH,
    L'Oréal, Hermès — le 5e exercice est systématiquement NaN, un
    artefact structurel de la fenêtre de données de la source, pas une
    vraie absence d'information) — exiger les 5 exercices à la fois
    faisait donc échouer ce critère pour la quasi-totalité des sociétés,
    y compris celles n'ayant jamais essuyé de perte. Un NaN au MILIEU de
    la série (un vrai trou de données, pas cet artefact de fenêtre)
    continue de faire échouer le critère normalement — seuls les
    exercices manquants en bout de série sont ignorés, pas n'importe
    lequel."""
    trimmed = list(years_cols)
    while trimmed and _is_missing(net_income[trimmed[-1]]):
        trimmed.pop()
    if not trimmed:
        return False
    return all(
        not _is_missing(net_income[col]) and net_income[col] > 0
        for col in trimmed
    )


def extract_ratios(
    financials, balance_sheet, cashflow, closes_by_year, shares_outstanding: float,
    current_price: float | None = None,
) -> dict:
    """
    Calcule les ratios bruts nécessaires aux fonctions de score à partir des
    états financiers yfinance (financials, balance_sheet, cashflow — colonnes
    = dates d'exercice, la plus récente en premier) et des cours de clôture
    par date d'exercice (closes_by_year, même clés que les colonnes).

    `current_price` (optionnel, audit I6) : cours du jour réellement
    récent (voir fetch_company_financials), utilisé à la place de
    closes_by_year pour le SEUL exercice le plus récent lors du calcul
    de current_pe/current_ev_ebitda/current_pb — sans lui, ces multiples
    "actuels" étaient calculés avec le cours de CLÔTURE D'EXERCICE
    FISCAL (potentiellement vieux de plusieurs mois), pas le cours du
    jour, faussant le facteur "Valorisation relative" et
    estimate_multiple_based_price (qui combine ce multiple "actuel" au
    vrai cours du jour). Les exercices antérieurs (moyenne 5 ans)
    restent sur closes_by_year, correctement — ils doivent refléter le
    prix de LEUR propre époque. Défaut None pour ne rien changer au
    comportement des appelants existants qui ne le fournissent pas
    (repli sur closes_by_year, comme avant)."""
    years_cols = list(financials.columns)  # plus récent en premier
    n_years = len(years_cols)
    latest = years_cols[0]

    revenue = get_row(financials, "Total Revenue", "Operating Revenue")
    # _get_row_or_nan (pas get_row) : trouvé en échec de production sur le
    # Nikkei 225 (ex : Kyowa Hakko Kirin, 4151.T) — EBIT présent mais aucune
    # ligne EBITDA/Normalized EBITDA chez yfinance pour cette entreprise,
    # sans que ce soit un établissement financier (pas dans
    # FINANCIAL_SECTOR_TICKERS). Un NaN isolé ici dégrade proprement
    # net_debt_ebitda/cagr_ebitda/fcf_conversion/EV-EBITDA vers leurs valeurs
    # neutres (0.0, gardes _is_missing déjà en place plus bas) plutôt que de
    # faire échouer toute l'entreprise — jugé préférable à un score partiel
    # manquant purement et simplement.
    ebitda = _get_row_or_nan(financials, "EBITDA", "Normalized EBITDA")
    # _get_row_or_nan (pas get_row) : trouvé en échec de production sur le
    # FTSE 100/FTSE MIB — gestionnaires d'actifs, trusts fermés et REIT
    # (3i Group, Aberdeen Group, Alliance Witan, F&C Investment Trust, ICG,
    # Pershing Square Holdings, Polar Capital Technology Trust, Scottish
    # Mortgage, Tritax Big Box REIT, Banca Mediolanum, FinecoBank) n'ont
    # AUCUNE ligne EBIT/Operating Income chez yfinance — leur compte de
    # résultat n'a pas la forme d'une entreprise opérationnelle classique,
    # sans pour autant être des banques/assureurs au sens de
    # FINANCIAL_SECTOR_TICKERS (exclues de cette méthodologie à dessein).
    # ROCE/ICR dégradent vers leurs valeurs neutres ci-dessous (gardes
    # _is_missing ajoutées) — ces entreprises restent notées sur leurs
    # autres facteurs (croissance, valorisation, momentum, actualité)
    # plutôt que d'être exclues entièrement du scoring.
    ebit = _get_row_or_nan(financials, "EBIT", "Operating Income", "Total Operating Income As Reported")
    net_income = get_row(financials, "Net Income", "Net Income Common Stockholders")
    tax_rate = get_row(financials, "Tax Rate For Calcs")

    total_debt = _get_row_or_nan(balance_sheet, "Total Debt")
    cash = get_row(balance_sheet, "Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments")
    equity = get_row(balance_sheet, "Stockholders Equity", "Common Stock Equity")
    # _get_row_or_nan (pas get_row) : ligne optionnelle, coût de la dette
    # implicite du WACC (audit I7, volet 1) — repli sur DEBT_INTEREST_RATE_PROXY
    # chez l'appelant (estimate_wacc) si absente/NaN, même convention que les
    # autres lignes optionnelles de cette fonction.
    interest_expense = _get_row_or_nan(financials, "Interest Expense", "Interest Expense Non Operating")

    # Replis en cascade : "Net PPE Purchase And Sale" (ex : Veolia
    # Environnement, pas de ligne "Capital Expenditure" isolée — nette les
    # cessions d'immobilisations contre les achats, proche du capex pur
    # tant que les cessions restent marginales) puis "Net Investment
    # Properties Purchase And Sale" (ex : Vonovia — une foncière investit
    # en achetant des immeubles de placement, pas des PPE industrielles ;
    # même convention de signe négatif pour les deux replis). _get_row_or_nan
    # (pas get_row) : trouvé en échec de production sur le Nikkei 225 — une
    # quinzaine d'entreprises très diverses (utilities, foncières,
    # ferroviaires, cimentiers...) n'ont AUCUNE des 3 lignes chez yfinance,
    # sans point commun sectoriel identifié (pas un cas "établissement
    # financier" comme pour extract_ratios_financial). fcf/fcf_normalized
    # dégradent déjà proprement vers 0.0 via leurs gardes _is_missing.
    capex = _get_row_or_nan(
        cashflow, "Capital Expenditure", "Net PPE Purchase And Sale",
        "Net Investment Properties Purchase And Sale",
    )
    # "Operating Cash Flow" absent chez certaines entreprises (ex : ASML
    # Holding, reporting IFRS) — dérivé depuis "Free Cash Flow" (= OCF +
    # capex, capex déjà négatif) quand disponible plutôt que d'échouer.
    op_cash_flow = _try_get_row(cashflow, "Operating Cash Flow")
    if op_cash_flow is None:
        free_cash_flow = _try_get_row(cashflow, "Free Cash Flow")
        if free_cash_flow is not None:
            op_cash_flow = free_cash_flow - capex
        else:
            raise KeyError(
                f"Aucune des lignes ('Operating Cash Flow',) ni du repli "
                f"('Free Cash Flow',) trouvée (lignes disponibles : {list(cashflow.index)})"
            )

    # _safe_value (pas un accès direct [latest]) : total_debt/cash/equity
    # viennent de balance_sheet, dont les colonnes ne correspondent pas
    # toujours exactement à celles de financials pour une entreprise donnée
    # (observé en production : financials remonte à une date que
    # balance_sheet/cashflow n'ont pas) — indexer par une date qui vient
    # d'un autre relevé lève sinon KeyError.
    total_debt_latest = _safe_value(total_debt, latest)
    cash_latest = _safe_value(cash, latest)
    equity_latest = _safe_value(equity, latest)
    interest_expense_latest = _safe_value(interest_expense, latest)
    implied_cost_of_debt = _compute_implied_cost_of_debt(interest_expense_latest, total_debt_latest)

    net_debt_latest = (
        total_debt_latest - cash_latest
        if not _is_missing(total_debt_latest) and not _is_missing(cash_latest) else 0.0
    )
    economic_assets_latest = equity_latest + net_debt_latest
    # `if X else default` seul ne suffit pas à écarter un NaN (bool(nan) est
    # True en Python) — d'où le `and not _is_missing(X)` en plus du test de
    # vérité déjà présent, pour ne jamais laisser un NaN se propager dans un
    # score final via une division silencieusement invalide.
    # not _is_missing(tax_rate[latest]) ajouté (trouvé en audit le
    # 2026-09-13, 3 tickers concernés : ENX.PA, FGR.PA, MBG.DE) : sans ce
    # garde, un tax_rate manquant laissait passer
    # `ebit[latest] * (1 - nan)` = NaN jusqu'à _clamp (voir _cagr ci-dessus
    # pour le même mécanisme de bug), qui l'attribuait à tort comme score
    # Rentabilité maximal (+10.0) au lieu d'une absence de donnée.
    # *_available (audit 2026-09-13) : ces conditions étaient déjà là pour
    # choisir le repli (0.0/10.0) en cas de donnée manquante, mais ce repli
    # traversait ensuite score_rentabilite/score_structure_financiere/
    # score_generation_cash SANS distinction avec une vraie donnée — un
    # ROCE "manquant" (0.0) face à un vrai coût du capital positif donnait
    # un score NÉGATIF (donnée absente lue comme mauvaise performance), et
    # une dette nette/EBITDA "manquante" (0.0) donnait au contraire un
    # score de +10.0 (donnée absente lue comme excellente structure
    # financière) — jamais neutre, jamais cohérent d'un facteur à l'autre.
    # Nommer explicitement la condition (au lieu de la laisser implicite
    # dans le repli) permet de la réutiliser telle quelle pour prévenir
    # score_rentabilite/score_structure_financiere/score_generation_cash
    # que la donnée manque, plutôt que de leur faire deviner à partir
    # d'une simple valeur qui a l'air plausible.
    roce_available = bool(
        economic_assets_latest and not _is_missing(economic_assets_latest)
        and not _is_missing(ebit[latest]) and not _is_missing(tax_rate[latest])
    )
    roce = (
        (ebit[latest] * (1 - tax_rate[latest]) / economic_assets_latest) * 100
        if roce_available else 0.0
    )
    # equity_latest > 0, pas seulement "non manquant" (audit Minor #7) :
    # des capitaux propres négatifs (rachats d'actions massifs, ex.
    # McDonald's) inversent le signe du ROE en un chiffre économiquement
    # absurde (ex. -478%) -- traité comme une donnée manquante, même
    # repli 0.0 que le reste de cette fonction, plutôt que d'afficher un
    # pourcentage trompeur.
    roe = (
        (net_income[latest] / equity_latest) * 100
        if equity_latest and not _is_missing(equity_latest) and equity_latest > 0 else 0.0
    )

    # > 0, pas seulement "non-nul" (audit 2026-09-24, constat C4) : un
    # EBITDA négatif rendait déjà `net_debt_ebitda_available` vrai (`bool`
    # sur un nombre négatif est True), donc le ratio dette nette/EBITDA
    # négatif — cas KHC (-5.3x), Renault (-8.9x) — passait pour une
    # vraie mesure de levier au lieu d'être traité comme une donnée
    # indisponible ; score_structure_financiere notait alors +10.0 (une
    # dette nette positive divisée par un EBITDA négatif donne un ratio
    # négatif, lu comme un endettement quasi nul).
    net_debt_ebitda_available = bool(
        ebitda[latest] and ebitda[latest] > 0 and not _is_missing(ebitda[latest])
    )
    net_debt_ebitda = net_debt_latest / ebitda[latest] if net_debt_ebitda_available else 0.0
    icr_available = bool(
        total_debt_latest and not _is_missing(total_debt_latest)
        and not _is_missing(ebit[latest])
    )
    # implied_cost_of_debt (audit I7 volet 1) en priorité, repli sur
    # DEBT_INTEREST_RATE_PROXY si non calculable (audit Minor #5, point 1) :
    # l'ICR utilisait encore le taux proxy fixe même quand un coût de la
    # dette propre à l'entreprise était déjà disponible pour le WACC juste
    # à côté — un reliquat du fix I7, pas une décision délibérée.
    icr_rate = implied_cost_of_debt if implied_cost_of_debt is not None else DEBT_INTEREST_RATE_PROXY
    icr = (
        ebit[latest] / (total_debt_latest * (icr_rate / 100))
        if icr_available else 10.0
    )  # proxy frais financiers si non isolés — parenthèses nécessaires
    # pour rester strictement identique à l'ancien littéral `* 0.03`
    # (l'associativité par défaut donnait `(total_debt * 3.0) / 100`, qui diffère
    # de `total_debt * 0.03` d'1 ULP sur ~35% des valeurs)
    # Neutre dès que l'UN des deux sous-indicateurs manque : moyenner un
    # score réel avec un repli déguisé donnerait un score à moitié
    # inventé, plus trompeur qu'une absence de donnée franche.
    structure_available = net_debt_ebitda_available and icr_available

    # CAGR lissé sur les 2 exercices les plus récents vs les 2 plus anciens
    # (plutôt qu'un simple point à point) pour réduire la sensibilité à une
    # année isolée atypique (ex : pic des prix de l'énergie en 2022 pour les
    # pétrolières) — voir Methodologie_Analyse_Indices.md §3.
    smoothing_window = 2 if n_years >= 4 else 1
    recent_cols = years_cols[:smoothing_window]
    old_cols = years_cols[-smoothing_window:]
    cagr_span = n_years - smoothing_window
    cagr_ca = _cagr(
        _window_average(revenue, old_cols), _window_average(revenue, recent_cols), cagr_span
    )
    cagr_ebitda = _cagr(
        _window_average(ebitda, old_cols), _window_average(ebitda, recent_cols), cagr_span
    )
    # Critère Graham (croissance des bénéfices, voir spec §6.6) : même calcul
    # que extract_ratios_financial (CAGR du résultat net lissé sur la même
    # fenêtre que cagr_ca/cagr_ebitda) — absent avant ce correctif, ce qui
    # faisait échouer silencieusement compute_graham_defensive_badge (repli
    # ratios.get("cagr_net_income", 0.0)) pour le profil standard, utilisé
    # par la grande majorité des sociétés.
    cagr_net_income = _cagr(
        _window_average(net_income, old_cols), _window_average(net_income, recent_cols), cagr_span
    )

    # FCF = Flux de trésorerie opérationnel - |Capex| (proxy OCF standard),
    # et non le montage "EBITDA - IS théorique - ΔBFR - investissements" décrit
    # dans Methodologie_Analyse_Indices.md §4 : le flux de trésorerie
    # opérationnel yfinance embarque déjà l'impôt effectivement payé et les
    # variations de BFR, ce qui est plus robuste que de les reconstruire à la
    # main sur 5 entreprises aux données hétérogènes.
    op_cash_flow_latest = _safe_value(op_cash_flow, latest)
    capex_latest = _safe_value(capex, latest)  # capex déjà négatif dans yfinance
    fcf = (
        op_cash_flow_latest + capex_latest
        if not _is_missing(op_cash_flow_latest) and not _is_missing(capex_latest) else 0.0
    )
    # > 0, même correctif que net_debt_ebitda_available juste au-dessus
    # (audit 2026-09-24, constat C4) : FCF et EBITDA tous deux négatifs
    # redonnent un ratio POSITIF, lu à tort comme une excellente
    # conversion de cash — cas MSTR (415%), RKLB (207%), Meituan (212%).
    fcf_conversion_available = bool(
        ebitda[latest] and ebitda[latest] > 0 and not _is_missing(ebitda[latest])
    )
    fcf_conversion = (fcf / ebitda[latest]) * 100 if fcf_conversion_available else 0.0

    # FCF lissé sur la même fenêtre que le CAGR (recent_cols, 1-2 exercices)
    # — utilisé comme point de départ du DCF à la place de `fcf` (le seul
    # dernier exercice) pour les entreprises cycliques, dont le FCF récent
    # peut être en haut ou en bas de cycle (voir estimate_valuation_targets).
    # Repli sur `fcf` si la fenêtre n'a aucun exercice exploitable.
    fcf_by_recent_year = []
    for col in recent_cols:
        ocf_value = _safe_value(op_cash_flow, col)
        capex_value = _safe_value(capex, col)
        if not _is_missing(ocf_value) and not _is_missing(capex_value):
            fcf_by_recent_year.append(ocf_value + capex_value)
    fcf_normalized = (
        sum(fcf_by_recent_year) / len(fcf_by_recent_year) if fcf_by_recent_year else fcf
    )

    ev_ebitda_by_year, pe_by_year, pb_by_year = [], [], []
    for col in years_cols:
        price = current_price if (col == years_cols[0] and current_price is not None) else closes_by_year.get(col)
        total_debt_value = _safe_value(total_debt, col)
        cash_value = _safe_value(cash, col)
        equity_value = _safe_value(equity, col)
        if (
            price is None
            # sharesOutstanding manquant chez yfinance (audit 2026-09-24,
            # constat C5) : `shares_outstanding` reçu vaut 0.0 par
            # convention (voir fetch_company_financials) — sans ce garde,
            # market_cap = price * 0 = 0 plus bas rendait EV/EBITDA
            # exactement égal à dette nette/EBITDA et P/E exactement à
            # 0.0x, publiés comme de vraies valeurs au lieu d'une
            # valorisation indisponible (13 sociétés touchées, dont
            # ALV.DE qui avait déclenché une alerte "entrée" sans aucune
            # valorisation réelle derrière).
            or not shares_outstanding
            or not ebitda[col]
            or not net_income[col]
            or _is_missing(ebitda[col])
            or _is_missing(net_income[col])
            or _is_missing(total_debt_value)
            or _is_missing(cash_value)
        ):
            continue
        market_cap = price * shares_outstanding
        net_debt_year = total_debt_value - cash_value
        ev_ebitda_by_year.append((market_cap + net_debt_year) / ebitda[col])
        pe_by_year.append(market_cap / net_income[col])
        # Critère Graham (P/B universel — voir spec §6.7) : gardé sur une
        # liste séparée, PAS bloqué par la même condition que ev_ebitda/pe
        # ci-dessus au-delà de ce qui est déjà vérifié (price/net_income) —
        # un exercice avec equity manquante est juste exclu de pb_by_year,
        # sans empêcher ev_ebitda_by_year/pe_by_year de recevoir cet
        # exercice s'ils sont par ailleurs valides.
        if equity_value and not _is_missing(equity_value):
            pb_by_year.append(market_cap / equity_value)

    current_ev_ebitda = ev_ebitda_by_year[0] if ev_ebitda_by_year else 0.0
    avg_ev_ebitda_5y = sum(ev_ebitda_by_year) / len(ev_ebitda_by_year) if ev_ebitda_by_year else 0.0
    current_pe = pe_by_year[0] if pe_by_year else 0.0
    avg_pe_5y = sum(pe_by_year) / len(pe_by_year) if pe_by_year else 0.0
    current_pb = pb_by_year[0] if pb_by_year else 0.0
    avg_pb_5y = sum(pb_by_year) / len(pb_by_year) if pb_by_year else 0.0

    # Critère Graham (structure financière — profil standard uniquement,
    # voir spec §6.2) : actif circulant / passif circulant du dernier
    # exercice. _get_row_or_nan (pas get_row) : cette ligne est réellement
    # absente chez certaines entreprises, pas un alias manquant à ajouter.
    current_assets_row = _get_row_or_nan(balance_sheet, "Current Assets", "Total Current Assets")
    current_liabilities_row = _get_row_or_nan(balance_sheet, "Current Liabilities", "Total Current Liabilities")
    current_assets_latest = _safe_value(current_assets_row, latest)
    current_liabilities_latest = _safe_value(current_liabilities_row, latest)
    current_ratio = (
        current_assets_latest / current_liabilities_latest
        if (
            not _is_missing(current_assets_latest)
            and not _is_missing(current_liabilities_latest)
            and current_liabilities_latest
        )
        else 0.0
    )

    # Critère Graham (stabilité des bénéfices, voir spec §6.3) : aucune
    # perte sur les exercices disponibles.
    no_loss_years = _compute_no_loss_years(net_income, years_cols)

    # Les deux listes se remplissent/se vident toujours ensemble (le même
    # `continue` du bloc ci-dessus saute l'année si ebitda OU net_income
    # manque), donc une seule condition suffit à couvrir les deux jambes
    # (EV/EBITDA et PER) du facteur Valorisation.
    valuation_available = bool(ev_ebitda_by_year)

    return {
        "roce": roce,
        "roce_available": roce_available,
        "roe": roe,
        "net_debt_ebitda": net_debt_ebitda,
        "icr": icr,
        "structure_available": structure_available,
        "cagr_ca": cagr_ca,
        "cagr_ebitda": cagr_ebitda,
        "cagr_net_income": cagr_net_income,
        "fcf_conversion": fcf_conversion,
        "fcf_conversion_available": fcf_conversion_available,
        "current_ev_ebitda": current_ev_ebitda,
        "avg_ev_ebitda_5y": avg_ev_ebitda_5y,
        "current_pe": current_pe,
        "avg_pe_5y": avg_pe_5y,
        "current_pb": current_pb,
        "avg_pb_5y": avg_pb_5y,
        "current_ratio": current_ratio,
        "no_loss_years": no_loss_years,
        "valuation_available": valuation_available,
        "fcf": fcf,
        "fcf_normalized": fcf_normalized,
        "net_debt": net_debt_latest,
        "equity": equity_latest,
        "tax_rate": tax_rate[latest],
        "total_debt": total_debt_latest,
        "implied_cost_of_debt": implied_cost_of_debt,
    }


def extract_ratios_financial(
    financials, balance_sheet, cashflow, closes_by_year, shares_outstanding: float,
    current_price: float | None = None,
) -> dict:
    """Variante d'extract_ratios pour les banques/assurances de
    FINANCIAL_SECTOR_TICKERS : ni EBITDA ni (pour les banques) EBIT
    n'existent dans leurs comptes yfinance — voir le commentaire sur
    FINANCIAL_SECTOR_TICKERS. Calcule ROE, ratio de levier (capitaux
    propres/actif total), conversion cash (OCF/résultat net), P/E et P/B
    plutôt que ROCE/dette nette-EBITDA/ICR/FCF-EBITDA/EV-EBITDA.

    `current_price` (optionnel, audit I6) : même correctif que
    extract_ratios — cours du jour utilisé à la place de closes_by_year
    pour le seul exercice le plus récent lors du calcul de
    current_pe/current_pb, les exercices antérieurs restant sur
    closes_by_year. Défaut None, rétrocompatible.

    fcf/cagr_ebitda/current_ev_ebitda/avg_ev_ebitda_5y sont tout de même
    présents dans le dict renvoyé, à des valeurs neutres (0.0) :
    estimate_valuation_targets() y accède sans condition pour toutes les
    entreprises, et ces valeurs neutres désactivent proprement le DCF et
    la valorisation par multiple EV/EBITDA via leur garde-fou déjà
    existant (fcf <= 0 -> None, current_ev_ebitda == 0 -> None) — la juste
    valeur repose alors uniquement sur l'approche patrimoniale (valeur
    comptable par action), une ancre usuelle pour ce secteur, plutôt que
    de construire un DCF avec un FCF ou une croissance d'EBITDA qui
    n'existent pas. `net_debt`, en revanche, est un VRAI calcul (dette
    totale - trésorerie du dernier exercice) depuis le 2026-09-13, pas une
    valeur neutre — sûr vis-à-vis du DCF (déjà désactivé par fcf=0.0 avant
    que net_debt ne soit utilisé) et nécessaire pour le profil trust
    d'investissement (voir TRUST_TICKERS), qui a une vraie notion de
    gearing contrairement à une banque."""
    years_cols = list(financials.columns)
    n_years = len(years_cols)
    latest = years_cols[0]

    revenue = get_row(financials, "Total Revenue", "Operating Revenue")
    net_income = get_row(financials, "Net Income", "Net Income Common Stockholders")
    tax_rate = get_row(financials, "Tax Rate For Calcs")

    total_assets = get_row(balance_sheet, "Total Assets")
    equity = get_row(balance_sheet, "Stockholders Equity", "Common Stock Equity")
    total_debt = _get_row_or_nan(balance_sheet, "Total Debt")
    # "cash" n'était pas extrait ici avant le profil trust (2026-09-13) :
    # net_debt était toujours forcé à 0.0 pour toutes les entreprises de ce
    # chemin, la dette nette d'une banque n'ayant pas de sens (sa "dette"
    # est faite de dépôts). Un trust d'investissement, en revanche, a bien
    # une vraie position de dette nette (voir score_structure_financiere_trust)
    # — calculée ici pour ne pas dupliquer l'extraction dans une fonction
    # séparée juste pour ce profil.
    cash = get_row(balance_sheet, "Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments")

    # "Operating Cash Flow" absent chez certaines entreprises (trouvé en
    # échec de production sur Swiss Life Holding SLHN.SW et Mapfre MAP.MC,
    # toutes deux méthodologie financière) — dérivé depuis "Free Cash Flow"
    # (= OCF + capex, capex déjà négatif) quand disponible, même repli que
    # dans extract_ratios plutôt que de faire échouer toute l'entreprise.
    op_cash_flow = _try_get_row(cashflow, "Operating Cash Flow")
    if op_cash_flow is None:
        capex = _get_row_or_nan(
            cashflow, "Capital Expenditure", "Net PPE Purchase And Sale",
            "Net Investment Properties Purchase And Sale",
        )
        free_cash_flow = _try_get_row(cashflow, "Free Cash Flow")
        if free_cash_flow is not None:
            op_cash_flow = free_cash_flow - capex
        else:
            raise KeyError(
                f"Aucune des lignes ('Operating Cash Flow',) ni du repli "
                f"('Free Cash Flow',) trouvée (lignes disponibles : {list(cashflow.index)})"
            )

    equity_latest = _safe_value(equity, latest)
    total_assets_latest = _safe_value(total_assets, latest)
    total_debt_latest = _safe_value(total_debt, latest)
    cash_latest = _safe_value(cash, latest)
    net_income_latest = _safe_value(net_income, latest)
    op_cash_flow_latest = _safe_value(op_cash_flow, latest)
    net_debt_latest = (
        total_debt_latest - cash_latest
        if not _is_missing(total_debt_latest) and not _is_missing(cash_latest) else 0.0
    )

    # equity_latest > 0 (audit Minor #7, même correctif que extract_ratios) :
    # des capitaux propres négatifs inversent le signe du ROE -- traité
    # comme une donnée manquante plutôt que de piloter le score financier/
    # trust (score_rentabilite_financiere) avec un chiffre économiquement
    # absurde.
    roe = (
        (net_income_latest / equity_latest) * 100
        if equity_latest and not _is_missing(equity_latest) and equity_latest > 0
        and not _is_missing(net_income_latest)
        else 0.0
    )
    leverage_ratio = (
        (equity_latest / total_assets_latest) * 100
        if total_assets_latest and not _is_missing(total_assets_latest) and not _is_missing(equity_latest)
        else 0.0
    )
    cash_conversion = (
        (op_cash_flow_latest / net_income_latest) * 100
        if net_income_latest and not _is_missing(net_income_latest) and not _is_missing(op_cash_flow_latest)
        else 0.0
    )

    smoothing_window = 2 if n_years >= 4 else 1
    recent_cols = years_cols[:smoothing_window]
    old_cols = years_cols[-smoothing_window:]
    cagr_span = n_years - smoothing_window
    cagr_ca = _cagr(
        _window_average(revenue, old_cols), _window_average(revenue, recent_cols), cagr_span
    )
    cagr_net_income = _cagr(
        _window_average(net_income, old_cols), _window_average(net_income, recent_cols), cagr_span
    )

    pe_by_year, pb_by_year = [], []
    for col in years_cols:
        price = current_price if (col == years_cols[0] and current_price is not None) else closes_by_year.get(col)
        equity_value = _safe_value(equity, col)
        if (
            price is None
            # sharesOutstanding manquant (audit 2026-09-24, constat C5) —
            # même correctif que le profil standard (extract_ratios) :
            # sans ce garde, market_cap = price * 0 = 0 rendait P/E et
            # P/B exactement à 0.0x au lieu d'une valorisation
            # indisponible.
            or not shares_outstanding
            or not net_income[col] or _is_missing(net_income[col])
            or not equity_value or _is_missing(equity_value)
        ):
            continue
        market_cap = price * shares_outstanding
        pe_by_year.append(market_cap / net_income[col])
        pb_by_year.append(market_cap / equity_value)

    current_pe = pe_by_year[0] if pe_by_year else 0.0
    avg_pe_5y = sum(pe_by_year) / len(pe_by_year) if pe_by_year else 0.0
    current_pb = pb_by_year[0] if pb_by_year else 0.0
    avg_pb_5y = sum(pb_by_year) / len(pb_by_year) if pb_by_year else 0.0

    # Critère Graham (stabilité des bénéfices, voir spec §6.3) : aucune
    # perte sur les exercices disponibles — même calcul que le profil
    # standard (extract_ratios), fonction partagée.
    no_loss_years = _compute_no_loss_years(net_income, years_cols)

    return {
        "roe": roe,
        "leverage_ratio": leverage_ratio,
        "cash_conversion": cash_conversion,
        "cagr_ca": cagr_ca,
        "cagr_net_income": cagr_net_income,
        "no_loss_years": no_loss_years,
        "current_pe": current_pe,
        "avg_pe_5y": avg_pe_5y,
        "current_pb": current_pb,
        "avg_pb_5y": avg_pb_5y,
        "equity": equity_latest,
        "tax_rate": tax_rate[latest],
        "total_debt": total_debt_latest,
        # net_debt réel (pas neutre) depuis le 2026-09-13 : sûr pour le DCF
        # (déjà désactivé par fcf=0.0 ci-dessous, qui court-circuite
        # estimate_dcf_price avant que net_debt ne soit utilisé), et
        # nécessaire pour score_structure_financiere_trust (profil trust).
        "net_debt": net_debt_latest,
        # Valeurs neutres pour désactiver proprement DCF / multiple EV-EBITDA
        # dans estimate_valuation_targets (voir docstring ci-dessus).
        "fcf": 0.0,
        "fcf_normalized": 0.0,
        "cagr_ebitda": 0.0,
        "current_ev_ebitda": 0.0,
        "avg_ev_ebitda_5y": 0.0,
    }


def extract_quarterly_growth(quarterly_financials) -> float | None:
    """CA du dernier trimestre publié vs le même trimestre il y a un an
    (%). None si moins de 5 trimestres sont disponibles (yfinance
    n'expose généralement que les 4-5 derniers) ou si une des deux
    valeurs est manquante/NaN/nulle ou négative.

    Simplification assumée : `cols[4]` est traité comme "le même
    trimestre il y a un an" en supposant une cadence trimestrielle
    régulière sans trou. Si le calendrier fiscal d'une entreprise est
    irrégulier, `cols[4]` pourrait être un trimestre différent —
    dégradation silencieuse vers une comparaison légèrement inexacte,
    jugé acceptable pour un signal secondaire à 10% de poids.
    """
    cols = list(quarterly_financials.columns)
    if len(cols) < 5:
        return None
    revenue = get_row(quarterly_financials, "Total Revenue", "Operating Revenue")
    latest, year_ago = revenue[cols[0]], revenue[cols[4]]
    if _is_missing(latest) or _is_missing(year_ago) or year_ago <= 0:
        return None
    return (latest / year_ago - 1) * 100


def build_financial_narrative_context(
    financials, balance_sheet, cashflow, quarterly_financials,
) -> str:
    """Formate les séries annuelles (jusqu'à ~4 ans, le plus récent en
    premier) et les derniers trimestres en un texte structuré, destiné à
    être injecté dans le prompt Claude — pas de calcul ici, seulement de
    la mise en forme brute. Une ligne 'non disponible' remplace toute
    valeur manquante plutôt que de faire échouer le formatage."""
    revenue = get_row(financials, "Total Revenue", "Operating Revenue")
    # _try_get_row (pas get_row) pour EBITDA/EBIT : absentes des comptes
    # yfinance des banques/assurances (voir FINANCIAL_SECTOR_TICKERS) — pas
    # une panne, ces notions n'existent pas pour un établissement financier.
    ebitda = _try_get_row(financials, "EBITDA", "Normalized EBITDA")
    ebit = _try_get_row(financials, "EBIT", "Operating Income", "Total Operating Income As Reported")
    net_income = get_row(financials, "Net Income", "Net Income Common Stockholders")
    equity = get_row(balance_sheet, "Stockholders Equity", "Common Stock Equity")
    total_debt = _get_row_or_nan(balance_sheet, "Total Debt")
    cash = get_row(balance_sheet, "Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments")
    # Replis en cascade : "Net PPE Purchase And Sale" (ex : Veolia
    # Environnement, pas de ligne "Capital Expenditure" isolée — nette les
    # cessions d'immobilisations contre les achats, proche du capex pur
    # tant que les cessions restent marginales) puis "Net Investment
    # Properties Purchase And Sale" (ex : Vonovia — une foncière investit
    # en achetant des immeubles de placement, pas des PPE industrielles ;
    # même convention de signe négatif pour les deux replis). _get_row_or_nan
    # (pas get_row) : une banque (ex : JPMorgan Chase, trouvé en échec de
    # production) n'a souvent AUCUNE des 3 lignes — pas une panne, la
    # notion de "capex industriel" n'existe pas pour un établissement
    # financier, et "Operating Cash Flow" (utilisé juste après) est de
    # toute façon directement disponible pour ces entreprises-là.
    capex = _get_row_or_nan(
        cashflow, "Capital Expenditure", "Net PPE Purchase And Sale",
        "Net Investment Properties Purchase And Sale",
    )
    # "Operating Cash Flow" absent chez certaines entreprises (ex : ASML
    # Holding, reporting IFRS) — dérivé depuis "Free Cash Flow" (= OCF +
    # capex, capex déjà négatif) quand disponible plutôt que d'échouer.
    # Même repli que dans extract_ratios (même limite yfinance). Si capex
    # est NaN (repli ci-dessus) le résultat de la dérivation est NaN aussi
    # (propagation normale, gérée par _is_missing plus bas) plutôt qu'une
    # valeur fausse.
    op_cash_flow = _try_get_row(cashflow, "Operating Cash Flow")
    if op_cash_flow is None:
        free_cash_flow = _try_get_row(cashflow, "Free Cash Flow")
        if free_cash_flow is not None:
            op_cash_flow = free_cash_flow - capex
        else:
            raise KeyError(
                f"Aucune des lignes ('Operating Cash Flow',) ni du repli "
                f"('Free Cash Flow',) trouvée (lignes disponibles : {list(cashflow.index)})"
            )

    def _fmt(value) -> str:
        return "non disponible" if value is None or _is_missing(value) else f"{value:,.0f}"

    lines = ["Comptes annuels (le plus récent en premier) :"]
    for col in financials.columns:
        equity_value = _safe_value(equity, col)
        total_debt_value = _safe_value(total_debt, col)
        cash_value = _safe_value(cash, col)
        op_cash_flow_value = _safe_value(op_cash_flow, col)
        capex_value = _safe_value(capex, col)
        net_debt = (
            total_debt_value - cash_value
            if not _is_missing(total_debt_value) and not _is_missing(cash_value) else None
        )
        fcf = (
            op_cash_flow_value + capex_value
            if not _is_missing(op_cash_flow_value) and not _is_missing(capex_value) else None
        )
        ebitda_value = ebitda[col] if ebitda is not None else None
        ebit_value = ebit[col] if ebit is not None else None
        lines.append(
            f"- {col.date() if hasattr(col, 'date') else col} : CA {_fmt(revenue[col])}, "
            f"EBITDA {_fmt(ebitda_value)}, EBIT {_fmt(ebit_value)}, "
            f"résultat net {_fmt(net_income[col])}, capitaux propres {_fmt(equity_value)}, "
            f"dette nette {_fmt(net_debt)}, FCF {_fmt(fcf)}"
        )

    lines.append("\nDerniers trimestres publiés (le plus récent en premier) :")
    # `len(...columns)` vérifie seulement qu'il y a des colonnes, pas que la
    # ligne "Total Revenue" existe dedans — insuffisant pour Air Liquide,
    # Michelin, Accor : yfinance leur renvoie un quarterly_financials avec
    # 1 colonne mais seulement des lignes de nombre d'actions (Diluted/Basic
    # Average Shares), jamais de chiffre d'affaires. Un vrai trou de données
    # trimestrielles côté source, pas une panne — get_row lèverait sinon un
    # KeyError non rattrapé qui ferait échouer toute l'entreprise.
    quarterly_revenue = None
    if len(quarterly_financials.columns):
        try:
            quarterly_revenue = get_row(quarterly_financials, "Total Revenue", "Operating Revenue")
        except KeyError:
            quarterly_revenue = None
    if quarterly_revenue is not None:
        for col in quarterly_financials.columns:
            lines.append(
                f"- {col.date() if hasattr(col, 'date') else col} : CA {_fmt(quarterly_revenue[col])}"
            )

    return "\n".join(lines)


def _column_date_iso(col) -> str:
    return col.date().isoformat() if hasattr(col, "date") else str(col)


def latest_quarter_date(quarterly_financials) -> str | None:
    """Date du trimestre le plus récent publié, format ISO (YYYY-MM-DD).
    None si aucune colonne (yfinance en panne, ou — cas rencontré en
    production pour LVMH/Schneider Electric/Danone — pas de
    quarterly_financials exploitable pour ce ticker du tout)."""
    cols = list(quarterly_financials.columns)
    if not cols:
        return None
    return _column_date_iso(cols[0])


def _resolve_financial_analysis_date(quarterly_financials, financials) -> str | None:
    """Date utilisée comme signal de fraîcheur pour l'analyse financière :
    le dernier trimestre publié si disponible, sinon le dernier exercice
    annuel en repli. Sans ce repli, une entreprise sans quarterly_financials
    exploitable (LVMH, Schneider Electric, Danone en pratique) verrait
    latest_quarter_date rester None indéfiniment — son analyse financière
    ne se régénérerait alors plus jamais (voir le mécanisme de carry-forward
    dans build_company_entry)."""
    quarter_date = latest_quarter_date(quarterly_financials)
    if quarter_date is not None:
        return quarter_date
    annual_cols = list(financials.columns)
    return _column_date_iso(annual_cols[0]) if annual_cols else None


MIN_STATEMENT_ROWS = 10       # un relevé annuel sain a ~40-50 lignes ; un
                              # relevé dégradé (observé en production sur
                              # Air Liquide/Michelin/Accor) n'en a que 2
                              # ('Diluted/Basic Average Shares'), sans
                              # lever d'exception
FETCH_RETRY_ATTEMPTS = 3
FETCH_RETRY_DELAY_SECONDS = 2.0


# Lignes dont la valeur la plus récente doit être exploitable pour
# qu'un relevé "balance_sheet" soit jugé sain (voir _latest_column_is_usable)
# — constat 2026-10-09 (MUV2.DE, reproductible sur 3 runs de production
# GitHub Actions consécutifs, diagnostic dédié à l'appui) : yfinance a
# renvoyé un bilan avec "Total Assets" correctement rempli pour 2025
# mais "Stockholders Equity" à NaN pour cette même date — un relevé
# "pas entièrement NaN" (le check générique ci-dessous, suffisant pour
# détecter un relevé totalement dégradé) laissait passer ce cas parce
# que d'autres lignes du bilan étaient bien renseignées.
#
# Limite connue acceptée (2026-10-09) : ce garde-fou déclenche bien le
# retry sur MUV2.DE (vérifié par test), mais les 3 tentatives tombent
# sur la MÊME réponse dégradée de Yahoo — un appel isolé hors de la
# boucle complète renvoyait la donnée correcte, donc ce n'est pas un
# trou de données à la source, mais un état soutenu (probablement un
# throttling Yahoo propre au volume de requêtes des runners GitHub,
# qui persiste plus longtemps que les ~6 secondes couvertes par les 3
# tentatives) — pas quelque chose qu'un retry rapide peut contourner
# sans ralentir tout le run pour un gain incertain. "Capitaux propres/
# actif total" affiche donc 0.0% pour MUV2.DE (score structure
# financière à -10) jusqu'à ce que Yahoo cesse de dégrader cette ligne
# précise pour ce ticker — même statut que HKD/FRED ou SWICH.AS
# (limite de données externes documentée, pas un bug du code).
_BALANCE_SHEET_CRITICAL_ROW_GROUPS = (
    ("Total Assets",),
    ("Stockholders Equity", "Common Stock Equity"),
)

# Même principe que ci-dessus pour "financials" — constat 2026-10-10 :
# 13 entreprises (Publicis, Euronext, Fresenius, Continental, GEA Group,
# Croda, Fresnillo, Halma, Intertek, Saipem, Sands China, Alstom, OCI),
# toutes de grandes capitalisations établies sur des secteurs variés,
# affichaient "Donnée indisponible (pas de ligne EBITDA/résultat net
# exploitable)" en valorisation — vérifié en direct via yfinance pour 3
# d'entre elles (Continental, Alstom, Fresnillo) : la ligne "EBITDA"
# existe bel et bien chez Yahoo à l'instant du contrôle, donc pas un
# vrai trou de données à la source, même famille de rate-limiting que
# le cas balance_sheet ci-dessus. Ne s'applique PAS aux tickers déjà
# connus pour n'avoir structurellement aucun EBITDA (FINANCIAL_SECTOR_TICKERS,
# TRUST_TICKERS) : exiger cette ligne pour eux ferait échouer les 3
# tentatives à chaque run, sans jamais pouvoir réussir.
#
# Limite connue acceptée (2026-10-10, run de production après ce
# correctif) : le retry se déclenche bien pour les 13 (vérifié par
# test), mais les 3 tentatives tombent sur la MÊME réponse dégradée —
# exactement le même constat que MUV2.DE (balance_sheet) juste
# au-dessus, deuxième confirmation indépendante que ce n'est pas un
# aléa que quelques secondes de retry peuvent contourner. Probablement
# une caractéristique de la plage d'IP des runners GitHub Actions côté
# Yahoo (edge/cache ou throttling soutenu), pas un état qui s'épuise
# avec le temps à l'intérieur d'un seul run — attendre plus longtemps
# entre les tentatives n'a pas été testé et n'est pas garanti d'aider.
# Pas de nouvelle tentative de correctif par retry sans une piste
# différente : même statut documenté que MUV2.DE/HKD/SWICH.AS plutôt
# que d'insister sur une approche qui a maintenant échoué deux fois.
_FINANCIALS_CRITICAL_ROW_GROUPS = (
    ("Net Income", "Net Income Common Stockholders"),
    ("EBITDA", "Normalized EBITDA"),
)


def _latest_column_is_usable(statement, attribute_name: str, ticker: str = "") -> bool:
    """Vrai si la colonne la plus récente du relevé contient les valeurs
    dont on a besoin en aval. Pour `balance_sheet` et `financials` (hors
    profil financier/trust, qui n'ont structurellement pas d'EBITDA),
    vérifie précisément les lignes critiques ci-dessus ; pour les autres
    cas, un garde-fou plus générique (la colonne n'est pas *entièrement*
    NaN) suffit, aucun cas de ligne précise dégradée n'y ayant été
    constaté à ce jour."""
    if statement.empty or len(statement.columns) == 0:
        return False
    latest_col = statement.columns[0]
    if attribute_name == "balance_sheet":
        groups = _BALANCE_SHEET_CRITICAL_ROW_GROUPS
    elif (
        attribute_name == "financials"
        and ticker not in FINANCIAL_SECTOR_TICKERS
        and ticker not in TRUST_TICKERS
    ):
        groups = _FINANCIALS_CRITICAL_ROW_GROUPS
    else:
        return not statement.iloc[:, 0].isna().all()
    return all(
        any(
            name in statement.index and not _is_missing(statement.loc[name, latest_col])
            for name in names
        )
        for names in groups
    )


def _fetch_statement_with_retry(ticker: str, attribute_name: str):
    """Certains appels yfinance renvoient occasionnellement un relevé
    dégradé (quasi vide, ou avec des valeurs manquantes sur la colonne
    la plus récente) sans lever d'exception, plutôt vu sur les tickers
    traités plus tard dans la boucle des entreprises (rate-limiting
    probable de Yahoo) — un diagnostic isolé sur ces mêmes tickers, hors
    de la boucle complète, renvoyait les données complètes : pas un
    vrai trou de données à la source. Un nouveau `yf.Ticker(...)` à
    chaque tentative (pas le même objet réutilisé) pour éviter de
    retomber sur un résultat mis en cache par yfinance."""
    statement = None
    for attempt in range(FETCH_RETRY_ATTEMPTS):
        statement = getattr(yf.Ticker(ticker), attribute_name)
        if len(statement.index) >= MIN_STATEMENT_ROWS and _latest_column_is_usable(statement, attribute_name, ticker):
            return statement
        if attempt < FETCH_RETRY_ATTEMPTS - 1:
            time.sleep(FETCH_RETRY_DELAY_SECONDS)
    return statement


def fetch_dividend_history(ticker_obj) -> pd.Series:
    """Historique complet des dividendes versés (yfinance
    Ticker.dividends, Series indexée par date d'ex-dividende, valeur =
    montant versé). Série vide si l'entreprise n'a jamais versé de
    dividende, ou si l'appel échoue — jamais d'exception."""
    try:
        return ticker_obj.dividends
    except Exception:
        return pd.Series(dtype=float)


# Lignes de `financials` (et `quarterly_financials`, même convention de
# libellés côté yfinance) qui ne sont PAS des montants monétaires — ne
# doivent jamais être multipliées par un taux de change (voir le
# câblage de la conversion devise dans fetch_company_financials,
# constat C1). "Tax Rate For Calcs" est un ratio (0.25 = 25%), pas une
# somme d'argent ; "Diluted/Basic Average Shares" sont des comptages
# d'actions (revue finale 2026-09-24, constat M1).
NON_MONETARY_FINANCIALS_ROWS = {"Tax Rate For Calcs", "Diluted Average Shares", "Basic Average Shares"}

# Lignes de `balance_sheet` qui ne sont PAS des montants monétaires —
# même principe que NON_MONETARY_FINANCIALS_ROWS ci-dessus : ce sont
# des comptages d'actions, pas des sommes d'argent (revue finale
# 2026-09-24, constat M1).
NON_MONETARY_BALANCE_SHEET_ROWS = {"Ordinary Shares Number", "Share Issued", "Treasury Shares Number"}


def fetch_company_financials(ticker: str) -> dict:
    if yf is None:
        raise RuntimeError("yfinance n'est pas installé (pip install yfinance)")
    t = yf.Ticker(ticker)
    financials = _fetch_statement_with_retry(ticker, "financials")
    balance_sheet = _fetch_statement_with_retry(ticker, "balance_sheet")
    cashflow = _fetch_statement_with_retry(ticker, "cashflow")
    quarterly_financials = t.quarterly_financials
    info = t.info
    shares_outstanding = info.get("sharesOutstanding") or 0.0
    beta = info.get("beta")
    sector = info.get("sector")
    history_ticker = PRICE_HISTORY_TICKER_OVERRIDE.get(ticker, ticker)
    history_source = yf.Ticker(history_ticker) if history_ticker != ticker else t
    history_df = history_source.history(period="6y")
    history = history_df["Close"]
    daily_volumes = (
        history_df["Volume"] if "Volume" in history_df.columns
        else pd.Series(dtype=float, index=history_df.index)
    )
    if info.get("currency") == "GBp":
        # LSE (bug racine trouvé et corrigé le 2026-09-13, condition
        # affinée le 2026-09-24) : yfinance renvoie les prix de CERTAINS
        # tickers londoniens en PENCE (GBp), alors que les comptes annuels
        # (bilan/résultat) sont en LIVRES (GBP) — un écart de convention
        # propre à la City, hérité de la période pré-décimalisation. Sans
        # cette conversion, tout `market_cap = price * shares_outstanding`
        # calculé en aval (P/E, P/B, EV/EBITDA, DCF, valorisation par
        # multiple, juste valeur) mélange les unités d'un facteur ~100.
        #
        # Le premier correctif supposait que TOUT ticker `.L` cote en
        # pence — faux : IHG.L/CPG.L cotent en USD, MTLN.L en EUR (double
        # cotation Londres pour des sociétés dont la devise de référence
        # n'est pas la livre), confirmé par requête directe à l'API Yahoo
        # Finance (`.../v8/finance/chart/<ticker>` → `meta.currency`).
        # Diviser leur prix par 100 les faisait apparaître ~100x moins
        # chers (IHG.L : juste valeur affichée à 70x le cours). `info`
        # (déjà récupéré plus haut dans cette fonction, aucun appel réseau
        # supplémentaire) porte ce même champ `currency` — `"GBp"` pour
        # les tickers réellement cotés en pence (HSBC, Barclays, Anglo
        # American...), autre chose (`"GBP"`, `"USD"`, `"EUR"`...) sinon.
        # Absent : ne pas diviser (repli prudent, cohérent avec le reste
        # du fichier — pas de conversion sans donnée pour la justifier).
        history = history / 100.0

    quote_currency = "GBP" if info.get("currency") == "GBp" else info.get("currency")
    financial_currency = info.get("financialCurrency")
    currency_mismatch_unresolved = False
    if financial_currency and quote_currency and financial_currency != quote_currency:
        # Devise de référence des comptes ≠ devise de cotation (audit
        # 2026-09-24, constat C1) : cas des doubles cotations / sociétés
        # dont le siège de reporting diffère de la place de cotation
        # principale (ex: AIA 1299.HK cote en HKD, comptes en USD — P/E
        # affiché à 129.2x au lieu de ~16.5x avant ce correctif, écart
        # correspondant exactement au taux HKD/USD). Convertit les 3
        # DataFrames de comptes vers la devise de cotation, à la source,
        # même principe que la conversion pence/livre juste au-dessus :
        # tout calcul en aval (market_cap = price * shares_outstanding
        # combiné à ces comptes) reste cohérent sans replâtrage
        # consommateur par consommateur.
        fx_rate = fetch_fx_rate(financial_currency, quote_currency)
        if fx_rate is not None:
            # "Tax Rate For Calcs" (ligne de `financials`) est un ratio
            # (ex: 0.25 = 25%), PAS un montant monétaire — la multiplier
            # par le taux de change la corromprait (0.25 * 7.8 = 1.95,
            # un taux d'imposition de 195%), ce qui fausserait ensuite
            # ROCE et le coût de la dette après impôt du WACC pour
            # TOUTES les sociétés à devise non réconciliée, pas
            # seulement celles visées par ce correctif. `balance_sheet`
            # porte elle aussi des lignes non monétaires — des comptages
            # d'actions ("Ordinary Shares Number", "Share Issued",
            # "Treasury Shares Number"), exclues ici selon le même
            # principe (revue finale 2026-09-24, constat M1). `cashflow`
            # ne porte aucune ligne de ce type (toutes ses lignes
            # extraites en aval — flux de trésorerie — sont des
            # montants) : convertie intégralement.
            monetary_rows = ~financials.index.isin(NON_MONETARY_FINANCIALS_ROWS)
            financials.loc[monetary_rows] = financials.loc[monetary_rows] * fx_rate
            # quarterly_financials alimente le texte injecté dans le
            # prompt d'analyse IA (build_financial_narrative_context) aux
            # côtés des comptes annuels ci-dessus — sans cette conversion,
            # les chiffres trimestriels restent dans financial_currency
            # pendant que les chiffres annuels passent en quote_currency,
            # mélangeant les deux devises dans un même texte (revue finale
            # 2026-09-24, constat I1 ; ex: AIA, revenu trimestriel
            # apparaissant ~1/31 de l'annuel au lieu de ~1/4).
            quarterly_monetary_rows = ~quarterly_financials.index.isin(NON_MONETARY_FINANCIALS_ROWS)
            quarterly_financials.loc[quarterly_monetary_rows] = quarterly_financials.loc[quarterly_monetary_rows] * fx_rate
            balance_sheet_monetary_rows = ~balance_sheet.index.isin(NON_MONETARY_BALANCE_SHEET_ROWS)
            balance_sheet.loc[balance_sheet_monetary_rows] = balance_sheet.loc[balance_sheet_monetary_rows] * fx_rate
            cashflow = cashflow * fx_rate
        else:
            currency_mismatch_unresolved = True

    if currency_mismatch_unresolved:
        # Devises non réconciliables (taux introuvable) : dégrade vers
        # shares_outstanding=0.0, qui fait déjà tomber proprement les
        # ratios prix/comptes (P/E, P/B, EV/EBITDA, valorisation — voir
        # extract_ratios, constat C5, déjà corrigé) sans invalider les
        # ratios purement comptables (ROE, ROCE, levier, croissance),
        # qui restent corrects même non convertis — ce sont des ratios
        # internes aux comptes, cohérents quelle que soit la devise.
        shares_outstanding = 0.0

    # Purge les lignes NaN en fin de serie (constate en production le
    # 2026-09-19 : 131 entreprises europeennes d'un coup, .iloc[-1]
    # retombant sur une cloture NaN cote yfinance a ce moment precis —
    # probablement un accroc ponctuel cote fournisseur, mais AUCUN champ
    # numerique ne doit jamais pouvoir devenir NaN en aval de cette ligne
    # : json.dump() ecrit NaN tel quel (JSON invalide au sens strict),
    # que JSON.parse()/Response.json() cote navigateur refuse
    # categoriquement — un seul NaN avait suffi a casser le chargement
    # d'indices.json pour TOUT le site, pas seulement l'entreprise
    # concernee. dropna() ici, a la source, au lieu d'un garde
    # consommateur par consommateur (meme raisonnement que la conversion
    # pence/livre juste au-dessus) : current_price retombe sur la
    # derniere cloture reellement valide plutot que sur rien, moins
    # perturbateur qu'un None generalise a chaque accroc ponctuel de
    # donnees.
    history = history.dropna()

    # Même index de dates que le Close déjà nettoyé (purge NaN + conversion
    # pence/livres FTSE ci-dessus) — le Volume n'a ni l'un ni l'autre besoin
    # (pas de notion de "pence" pour un volume), mais doit rester aligné sur
    # les mêmes dates, sinon les deux séries se désynchronisent silencieusement.
    daily_volumes = daily_volumes.reindex(history.index)

    closes_by_year = {}
    for col in financials.columns:
        target_date = col.date() if hasattr(col, "date") else col
        window = history[history.index.date <= target_date] if hasattr(history.index, "date") else history
        if len(window):
            closes_by_year[col] = float(window.iloc[-1])

    current_price = float(history.iloc[-1]) if len(history) else None
    ma200 = float(history.tail(200).mean()) if len(history) else None
    ecart_pct_ma200 = (
        (current_price - ma200) / ma200 * 100
        if current_price is not None and ma200 else None
    )

    try:
        # `indices.yml` tourne quotidiennement (06:00 UTC) : la dernière
        # semaine du resample("W") est donc quasi toujours EN COURS, pas
        # complète. Avec .sum(), cette semaine partielle est comparée à
        # une moyenne de 30 semaines COMPLÈTES * 1.5 — un run du mardi
        # n'a que ~1/5 du volume d'une semaine pleine, donc
        # volume_confirme devient un bruit dépendant du jour de la
        # semaine plutôt qu'un vrai signal de volume. .mean() calcule le
        # volume journalier MOYEN de la semaine, comparable qu'elle soit
        # pleine ou partielle (même traitement pour la semaine courante
        # que pour les 30 semaines de référence dans
        # classify_weinstein_stage, donc la comparaison reste cohérente).
        # Effet de bord bienvenu : une semaine sans aucun jour de bourse
        # (cluster de jours fériés) donne NaN plutôt que 0.0, et
        # .mean() sur la fenêtre de référence l'exclut automatiquement
        # au lieu de tirer la moyenne vers le bas.
        #
        # Enveloppé dans un try/except (contrainte du plan : aucune
        # exception liée à Weinstein ne doit jamais se propager) — sans
        # ça, une exception ici remonterait jusqu'au bloc except par
        # entreprise de main(), faisant disparaître toute l'entreprise
        # de docs/indices.json, pas seulement ses champs Weinstein.
        weekly_closes = history.resample("W").last().dropna()
        weekly_volumes = daily_volumes.resample("W").mean()
        weinstein = classify_weinstein_stage(weekly_closes, weekly_volumes)
    except Exception:
        weinstein = {"stage": None, "stage_label": "Neutre", "volume_confirme": False}

    dividends = fetch_dividend_history(t)
    if info.get("currency") == "GBp":
        # Même conversion pence -> livres que pour `history` ci-dessus (voir
        # le commentaire détaillé plus haut) : yfinance reporte aussi les
        # dividendes des tickers londoniens concernés (HSBC, Barclays, Anglo
        # American...) en pence, pas en livres. Sans cette division, chaque
        # montant de dividende affiché en aval (rendement sur coût, cumul
        # perçu, revenu projeté) est ~100x trop élevé.
        dividends = dividends / 100.0
    # Purge les valeurs non finies (même précaution que `history.dropna()`
    # plus haut, même motif : un seul NaN écrit par json.dump() (appelé avec
    # allow_nan=False dans update_dividend_history) fait échouer l'écriture
    # en cours de route et corrompt le fichier, qui dégrade alors vers `[]`
    # — de façon PERMANENTE si yfinance renvoie ce NaN systématiquement pour
    # le même ticker, pas seulement lors d'un accroc ponctuel.
    dividends = dividends.dropna()
    dividend_streak_years = compute_dividend_streak_years(dividends)

    if ticker in SHARES_OUTSTANDING_FROM_MARKET_CAP_TICKERS and not currency_mismatch_unresolved:
        market_cap = info.get("marketCap")
        if market_cap and current_price:
            shares_outstanding = market_cap / current_price

    is_financial = ticker in FINANCIAL_SECTOR_TICKERS
    is_trust = ticker in TRUST_TICKERS
    if is_financial or is_trust:
        # Les trusts partagent l'extraction "profil financier" (ROE, levier,
        # P/B...) avec les banques/assurances — pas parce que ce sont des
        # banques, mais parce qu'ils partagent le même trou de données chez
        # yfinance (pas d'EBITDA/EBIT exploitable) et que extract_ratios_financial
        # calcule déjà tout ce dont le profil trust a besoin (roe, equity,
        # cagr_ca/cagr_net_income, current_pb — le proxy de décote/prime sur
        # NAV). Seul le SCORING diverge ensuite (voir build_company_entry).
        ratios = extract_ratios_financial(
            financials, balance_sheet, cashflow, closes_by_year, shares_outstanding, current_price,
        )
    else:
        ratios = extract_ratios(
            financials, balance_sheet, cashflow, closes_by_year, shares_outstanding, current_price,
        )
    ratios["is_financial"] = is_financial
    ratios["is_trust"] = is_trust
    ratios["sector"] = SECTOR_OVERRIDE_BY_TICKER.get(ticker) or sector
    ratios["ecart_pct_ma200"] = ecart_pct_ma200
    ratios["stage"] = weinstein["stage"]
    ratios["stage_label"] = weinstein["stage_label"]
    ratios["volume_confirme"] = weinstein["volume_confirme"]
    ratios["dividend_streak_years"] = dividend_streak_years
    try:
        # Même précaution que build_financial_narrative_context pour le
        # même motif (voir son commentaire) : une entreprise dont le
        # quarterly_financials a des colonnes mais pas la ligne CA ne doit
        # pas faire échouer toute l'entreprise pour un sous-signal
        # secondaire (10% du score).
        ratios["quarterly_yoy_growth_ca"] = extract_quarterly_growth(quarterly_financials)
    except KeyError:
        ratios["quarterly_yoy_growth_ca"] = None
    ratios["financial_context"] = build_financial_narrative_context(
        financials, balance_sheet, cashflow, quarterly_financials
    )
    ratios["latest_quarter_date"] = _resolve_financial_analysis_date(quarterly_financials, financials)
    ratios["current_price"] = current_price
    ratios["ma200"] = ma200
    ratios["shares_outstanding"] = shares_outstanding
    ratios["beta"] = beta
    ratios["_price_history_daily"] = [
        {"date": idx.strftime("%Y-%m-%d"), "ticker": ticker, "price": float(val)}
        for idx, val in history.items()
    ]
    # Meme principe que _price_history_daily, pour le volume (constat
    # 2026-10-12 : la routine hebdomadaire de raisonnement IA sur
    # actualite+volume ne peut pas appeler yfinance en direct depuis son
    # bac a sable cloud, reseau bloque par la politique de l'environnement
    # — elle lit donc depuis le depot comme pour le prix, via ce nouveau
    # docs/volume_history.json plutot que de dependre d'un acces reseau
    # qu'elle n'a pas). daily_volumes est deja reindexe sur history.index
    # (memes dates), donc dropna() ecarte les jours sans valeur de volume
    # exploitable sans desynchroniser les deux historiques.
    ratios["_volume_history_daily"] = [
        {"date": idx.strftime("%Y-%m-%d"), "ticker": ticker, "volume": float(val)}
        for idx, val in daily_volumes.dropna().items()
    ]
    ratios["_dividend_history"] = [
        {"date": idx.strftime("%Y-%m-%d"), "ticker": ticker, "amount": float(val)}
        for idx, val in dividends.items()
    ]
    ratios["quote_currency"] = quote_currency
    return ratios


NEWS_RSS_URL = "https://news.google.com/rss/search"
NEWS_MAX_ITEMS = 5


def parse_news_rss(xml_bytes: bytes) -> list[dict]:
    """Extrait titre/date/lien/source des N premiers <item> d'un flux RSS Google News."""
    root = ET.fromstring(xml_bytes)
    items = []
    for item in root.findall(".//item")[:NEWS_MAX_ITEMS]:
        title = item.findtext("title", default="")
        link = item.findtext("link", default="")
        pub_date_raw = item.findtext("pubDate", default="")
        source = item.findtext("source", default="")
        try:
            date_str = parsedate_to_datetime(pub_date_raw).strftime("%Y-%m-%d")
        except (TypeError, ValueError):
            date_str = ""
        items.append({"title": title, "date": date_str, "link": link, "source": source})
    return items


def fetch_news(company_name: str, previous_classifications: dict | None = None) -> list[dict]:
    """`previous_classifications` (optionnel, {lien: {summary, sentiment,
    importance}}) permet de réutiliser la classification déjà attribuée à
    une actu déjà vue lors d'un run précédent au lieu de rappeler Claude —
    évite qu'un même article change de classification d'un jour à l'autre
    (voir load_previous_company_analyses) et réduit le nombre d'appels."""
    params = {"q": company_name, "hl": "fr", "gl": "FR", "ceid": "FR:fr"}
    resp = requests.get(NEWS_RSS_URL, params=params, timeout=15)
    resp.raise_for_status()
    items = parse_news_rss(resp.content)
    previous_classifications = previous_classifications or {}
    for item in items:
        cached = previous_classifications.get(item["link"])
        if cached is not None:
            item["summary"] = cached.get("summary")
            item["sentiment"] = cached.get("sentiment")
            item["importance"] = cached.get("importance") or "mineure"
            continue
        article_text = fetch_article_text(item["link"])
        result = summarize_news_item(item["title"], company_name, article_text)
        item["summary"] = result["summary"]
        item["sentiment"] = result["sentiment"]
        item["importance"] = result["importance"]
    return items


ARTICLE_TEXT_MAX_CHARS = 4000


def fetch_article_text(url: str) -> str | None:
    """Récupère la page d'un article (la redirection Google News est suivie
    automatiquement par requests) et en extrait le texte principal via
    trafilatura. Renvoie None sur tout échec — statut HTTP, erreur réseau,
    page bloquée (paywall/anti-bot), extraction vide.

    Utilise un `except Exception` volontairement large : contrairement au
    reste du fichier, cette fonction dialogue avec des pages web tierces
    dont les modes d'échec (HTML malformé, timeout, blocage) ne sont pas un
    contrat stable qu'on peut énumérer précisément — le contrat de cette
    fonction est justement de ne jamais lever, quoi qu'il arrive côté page
    externe.
    """
    try:
        resp = requests.get(url, timeout=10, headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
        text = trafilatura.extract(resp.text)
    except Exception:
        return None
    if not text:
        return None
    return text[:ARTICLE_TEXT_MAX_CHARS]


ANTHROPIC_API_URL = "https://api.anthropic.com/v1/messages"
# claude-haiku-5-5 (2026-10-30) : meme gamme Haiku, generation actuelle au
# lieu de claude-haiku-4-5-20251001 -- 10x moins cher (0.10$/0.50$ contre
# 1$/5$ par MTok), trouve en diagnostiquant un vrai epuisement de credit
# Anthropic le 2026-10-29/30 (voir indices.yml, ~710 entreprises/jour).
ANTHROPIC_MODEL = "claude-haiku-5-5"

# Plafond de depense quotidien pour les deux appels Claude de ce fichier
# (resumes d'actualites + analyse financiere) -- garde-fou, pas une limite
# d'usage normal, meme principe que assistant_ia/usage.py. Necessaire
# depuis le 2026-10-30 : ce fichier pouvait generer jusqu'a 710 analyses
# par run sans aucun plafond -- le plus gros poste de depense reel du
# projet ce jour-la, trouve en diagnostiquant un vrai epuisement de
# credit Anthropic. Une regeneration non faite aujourd'hui faute de
# budget reste simplement differee : le cache par trimestre (voir
# build_company_entry) la retentera au prochain run, elle n'est jamais
# perdue, juste repoussee.
INDICES_AI_DAILY_BUDGET_USD = 15.0
INDICES_AI_USAGE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "indices_ai_usage_today.json")
INDICES_AI_PRICE_PER_MTOK_USD = {
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50},
    "claude-opus-5-5": {"input": 4.0, "output": 20.0},
}


def _load_indices_ai_usage(path: str = INDICES_AI_USAGE_PATH) -> dict:
    """Depense connue du jour (UTC via date.today(), environnement
    GitHub Actions). Fichier absent/corrompu/date differente -> total a
    zero, jamais d'exception (meme contrat que assistant_ia.usage.load_usage)."""
    today = date.today().isoformat()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return {"date": today, "total_usd": 0.0}
    if not isinstance(data, dict) or data.get("date") != today:
        return {"date": today, "total_usd": 0.0}
    total = data.get("total_usd")
    if not isinstance(total, (int, float)) or isinstance(total, bool):
        return {"date": today, "total_usd": 0.0}
    return {"date": today, "total_usd": float(total)}


def _record_indices_ai_usage(
    model: str, input_tokens: int, output_tokens: int, path: str = INDICES_AI_USAGE_PATH,
) -> None:
    """Ajoute le cout d'un appel au total du jour. Degrade silencieusement
    sur echec d'ecriture (meme philosophie que journal.append_run) --
    jamais une raison de faire echouer la generation qui vient de reussir."""
    prices = INDICES_AI_PRICE_PER_MTOK_USD.get(model)
    if prices is None:
        return
    cout = (input_tokens / 1_000_000) * prices["input"] + (output_tokens / 1_000_000) * prices["output"]
    nouveau_total = _load_indices_ai_usage(path)["total_usd"] + cout
    try:
        dirname = os.path.dirname(path)
        if dirname:
            os.makedirs(dirname, exist_ok=True)
        tmp_path = f"{path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump({"date": date.today().isoformat(), "total_usd": nouveau_total}, fh)
        os.replace(tmp_path, path)
    except Exception:
        pass


def _indices_ai_budget_exceeded(path: str = INDICES_AI_USAGE_PATH) -> bool:
    return _load_indices_ai_usage(path)["total_usd"] >= INDICES_AI_DAILY_BUDGET_USD


# Plafonds $/semaine et $/mois (2026-10-30, voir
# docs/superpowers/specs/2026-10-30-financial-analysis-on-demand-design.md) :
# le plafond jour seul ne protege pas contre une accumulation etalee sur
# plusieurs jours (ex. la generation a la demande d'un grand nombre de
# tickers distincts sur quelques jours) -- ces deux plafonds s'ajoutent
# au plafond jour, pas a sa place. Volontairement inferieurs a 7x/30x le
# plafond jour : la demande reelle attendue (quelques tickers par jour)
# est bien plus basse que le plafond jour lui-meme.
INDICES_AI_WEEKLY_BUDGET_USD = 30.0
INDICES_AI_MONTHLY_BUDGET_USD = 75.0
INDICES_AI_WEEKLY_USAGE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "indices_ai_usage_week.json")
INDICES_AI_MONTHLY_USAGE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "indices_ai_usage_month.json")


def _week_key() -> str:
    iso_year, iso_week, _ = date.today().isocalendar()
    return f"{iso_year}-W{iso_week:02d}"


def _month_key() -> str:
    return date.today().strftime("%Y-%m")


def _load_indices_ai_usage_period(path: str, period_key: str) -> dict:
    """Generalisation de _load_indices_ai_usage a une cle de periode
    arbitraire (semaine ISO ou mois) -- meme contrat (jamais
    d'exception, degrade a zero sur fichier absent/corrompu/perime)."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return {"period_key": period_key, "total_usd": 0.0}
    if not isinstance(data, dict) or data.get("period_key") != period_key:
        return {"period_key": period_key, "total_usd": 0.0}
    total = data.get("total_usd")
    if not isinstance(total, (int, float)) or isinstance(total, bool):
        return {"period_key": period_key, "total_usd": 0.0}
    return {"period_key": period_key, "total_usd": float(total)}


def _record_indices_ai_usage_period(
    model: str, input_tokens: int, output_tokens: int, path: str, period_key: str,
) -> None:
    prices = INDICES_AI_PRICE_PER_MTOK_USD.get(model)
    if prices is None:
        return
    cout = (input_tokens / 1_000_000) * prices["input"] + (output_tokens / 1_000_000) * prices["output"]
    nouveau_total = _load_indices_ai_usage_period(path, period_key)["total_usd"] + cout
    try:
        dirname = os.path.dirname(path)
        if dirname:
            os.makedirs(dirname, exist_ok=True)
        tmp_path = f"{path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump({"period_key": period_key, "total_usd": nouveau_total}, fh)
        os.replace(tmp_path, path)
    except Exception:
        pass


def _indices_ai_weekly_budget_exceeded(path: str = INDICES_AI_WEEKLY_USAGE_PATH) -> bool:
    return _load_indices_ai_usage_period(path, _week_key())["total_usd"] >= INDICES_AI_WEEKLY_BUDGET_USD


def _indices_ai_monthly_budget_exceeded(path: str = INDICES_AI_MONTHLY_USAGE_PATH) -> bool:
    return _load_indices_ai_usage_period(path, _month_key())["total_usd"] >= INDICES_AI_MONTHLY_BUDGET_USD


def _indices_ai_any_budget_exceeded(
    daily_path: str = INDICES_AI_USAGE_PATH,
    weekly_path: str = INDICES_AI_WEEKLY_USAGE_PATH,
    monthly_path: str = INDICES_AI_MONTHLY_USAGE_PATH,
) -> bool:
    """Point d'entree unique pour les 4 sites d'appel (summarize_news_item/
    generate_financial_analysis ici, summarize_commodity_news_item/
    generate_commodity_analysis dans commodity_news.py) : aucun des trois
    plafonds ne peut etre depasse sans que l'appel soit bloque."""
    return (
        _indices_ai_budget_exceeded(path=daily_path)
        or _indices_ai_weekly_budget_exceeded(path=weekly_path)
        or _indices_ai_monthly_budget_exceeded(path=monthly_path)
    )


def _record_all_indices_ai_usage(
    model: str, input_tokens: int, output_tokens: int,
    daily_path: str = INDICES_AI_USAGE_PATH,
    weekly_path: str = INDICES_AI_WEEKLY_USAGE_PATH,
    monthly_path: str = INDICES_AI_MONTHLY_USAGE_PATH,
) -> None:
    """Enregistre le cout d'un appel sur les trois fenetres a la fois --
    point d'entree unique symmetrique a _indices_ai_any_budget_exceeded."""
    _record_indices_ai_usage(model, input_tokens, output_tokens, path=daily_path)
    _record_indices_ai_usage_period(model, input_tokens, output_tokens, weekly_path, _week_key())
    _record_indices_ai_usage_period(model, input_tokens, output_tokens, monthly_path, _month_key())


# Frequence max par ticker (2026-10-30, meme design) : evite qu'un pic
# de trafic sur UNE seule entreprise consomme le plafond $ a lui seul,
# meme si le trimestre a re-change entre-temps.
INDICES_AI_TICKER_COOLDOWN_HOURS = 24
INDICES_AI_TICKER_COOLDOWN_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "indices_ai_ticker_cooldown.json")


def _ticker_cooldown_active(ticker: str, path: str = INDICES_AI_TICKER_COOLDOWN_PATH) -> bool:
    """True si ce ticker a deja ete regenere il y a moins de
    INDICES_AI_TICKER_COOLDOWN_HOURS. Fichier absent/corrompu/entree
    absente -> False (jamais de blocage par defaut), jamais d'exception."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    horodatage = data.get(ticker)
    if not isinstance(horodatage, str):
        return False
    try:
        dernier = datetime.fromisoformat(horodatage)
    except ValueError:
        return False
    return datetime.now() - dernier < timedelta(hours=INDICES_AI_TICKER_COOLDOWN_HOURS)


def _record_ticker_generated(ticker: str, path: str = INDICES_AI_TICKER_COOLDOWN_PATH) -> None:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    data[ticker] = datetime.now().isoformat()
    try:
        dirname = os.path.dirname(path)
        if dirname:
            os.makedirs(dirname, exist_ok=True)
        tmp_path = f"{path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp_path, path)
    except Exception:
        pass


def summarize_news_item(title: str, company_name: str, article_text: str | None) -> dict:
    """Génère un résumé/contexte (1-2 phrases en français), une
    classification de sentiment et un niveau d'importance pour
    l'entreprise via l'API Anthropic, en un seul appel. Renvoie
    {"summary": "", "sentiment": 0, "importance": "mineure"} sur tout
    échec (clé API absente, erreur réseau, réponse HTTP non-200, JSON
    malformé) — ne lève jamais, même justification que
    fetch_article_text (dialogue avec un service tiers dont on ne peut
    pas énumérer précisément tous les modes d'échec). "mineure" en repli
    par défaut plutôt que "majeure" : une classification ratée ne doit
    jamais gonfler artificiellement le poids d'une actu ni déclencher à
    tort l'alerte "actu majeure"."""
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        return {"summary": "", "sentiment": 0, "importance": "mineure"}
    if _indices_ai_any_budget_exceeded():
        return {"summary": "", "sentiment": 0, "importance": "mineure"}

    if article_text:
        prompt = (
            f"Voici un article de presse concernant l'entreprise {company_name}, "
            f"titré « {title} ».\n\nContenu de l'article :\n{article_text}\n\n"
            "En 1 à 2 phrases en français, résume le contexte et l'enjeu "
            "principal de cet article pour cette entreprise. Sois factuel et "
            "neutre, sans donner de conseil d'investissement."
        )
    else:
        prompt = (
            f"Voici uniquement le titre d'un article de presse concernant "
            f"l'entreprise {company_name} : « {title} ».\n\n"
            "Le contenu de l'article n'est pas disponible. En 1 phrase en "
            "français, propose un contexte prudent et hypothétique à partir "
            "de ce titre seul (formule-le comme une supposition, par exemple "
            "« Cet article suggère que... », sans jamais affirmer de faits "
            "que le titre seul ne permet pas de confirmer)."
        )

    prompt += (
        "\n\nÉvalue aussi l'importance de cette actu pour l'entreprise, "
        "sur 3 niveaux :\n"
        "- \"majeure\" : OPA/fusion-acquisition, changement de direction "
        "générale (PDG/DG), avertissement sur résultats ou révision "
        "significative de la guidance, procédure judiciaire/réglementaire "
        "à fort impact, choc macro ou sectoriel touchant directement "
        "l'entreprise.\n"
        "- \"notable\" : résultats trimestriels sans avertissement, "
        "partenariat ou contrat commercial significatif, mouvement de "
        "matières premières pertinent pour le secteur de l'entreprise.\n"
        "- \"mineure\" : tout le reste (actualité générale, simple "
        "mention, communication mineure).\n\n"
        "Réponds uniquement avec un objet JSON valide, sans texte "
        "autour, de la forme : "
        '{"summary": "...", "sentiment": -1|0|1, "importance": '
        '"mineure"|"notable"|"majeure"} '
        "où sentiment vaut -1 si l'actu est plutôt défavorable pour "
        "l'entreprise, 0 si neutre ou mixte, 1 si plutôt favorable."
    )

    try:
        resp = requests.post(
            ANTHROPIC_API_URL,
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": ANTHROPIC_MODEL,
                "max_tokens": 200,
                # effort "low" explicite (2026-10-30, audit de cout) : sans ca,
                # Haiku 5.5 tourne par defaut en thinking adaptatif + effort
                # "medium" pour une simple classification sentiment/importance
                # en 1-2 phrases -- un cout de reflexion cache sur le site
                # d'appel le plus frequent du fichier (jusqu'a ~3500 appels/jour).
                "output_config": {"effort": "low"},
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=20,
        )
        resp.raise_for_status()
        data = resp.json()
        usage = data.get("usage", {})
        _record_all_indices_ai_usage(ANTHROPIC_MODEL, usage.get("input_tokens", 0), usage.get("output_tokens", 0))
        text = data["content"][0]["text"].strip()
        if text.startswith("```"):
            text = text.strip("`")
            if "\n" in text:
                text = text.split("\n", 1)[1]
        parsed = json.loads(text)
        summary = str(parsed.get("summary", "")).strip()
        sentiment = parsed.get("sentiment", 0)
        importance = parsed.get("importance", "mineure")
        if importance not in NEWS_IMPORTANCE_LEVELS:
            importance = "mineure"
        if sentiment not in (-1, 0, 1):
            sentiment = 0
        return {"summary": summary, "sentiment": sentiment, "importance": importance}
    except Exception:
        return {"summary": "", "sentiment": 0, "importance": "mineure"}


# claude-opus-5-5 (2026-10-30) : meme gamme Opus, generation actuelle au
# lieu de claude-opus-5 -- ~20% moins cher (4$/20$ contre 5$/25$ par MTok),
# meme palier de qualite. Le passage eventuel a Sonnet (moins cher mais
# gamme differente) se decide separement, apres comparaison reelle.
ANTHROPIC_MODEL_ANALYSIS = "claude-opus-5-5"

FINANCIAL_ANALYSIS_SYSTEM_PROMPT = """Tu es un analyste financier qui \
applique la méthode du Vernimmen (synthèse du diagnostic financier : \
rentabilité économique et financière, structure financière et \
solvabilité, analyse de la trésorerie et du free cash-flow, dynamique \
récente) à une entreprise cotée. Rédige une analyse structurée en \
français, factuelle, sans conseil d'investissement ni recommandation \
d'achat/vente, à partir des seules données fournies."""


def generate_financial_analysis(
    company_name: str, financial_context: str, ratios_summary: str,
    ticker: str | None = None,
) -> str | None:
    """Génère l'analyse financière via Claude Opus 5.5 (thinking
    adaptatif — tâche de raisonnement/rédaction, pas de classification
    simple). None si la clé API est absente ou en cas d'échec — jamais
    d'exception, même contrat que summarize_news_item.

    `ticker` (optionnel, 2026-10-30) : active le cooldown par ticker en
    plus des plafonds $ -- None desactive cette verification (les
    appelants existants qui ne passent que 3 arguments ne sont pas
    affectes)."""
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        return None
    if _indices_ai_any_budget_exceeded():
        return None
    if ticker is not None and _ticker_cooldown_active(ticker):
        return None

    prompt = (
        f"Entreprise : {company_name}\n\n{financial_context}\n\n"
        f"Ratios déjà calculés (ne pas les recalculer, les interpréter) :\n"
        f"{ratios_summary}\n\n"
        "Rédige une analyse structurée avec ces sections, dans cet "
        "ordre : diagnostic global (2-3 phrases), structure financière "
        "et solvabilité, rentabilité économique et financière, analyse "
        "de la trésorerie et du free cash-flow, dynamique récente "
        "(dernier trimestre vs tendance), synthèse.\n\n"
        "Réponds uniquement avec un objet JSON valide, sans texte "
        "autour, de la forme : {\"analysis_html\": \"...\"} où la valeur "
        "est le texte de l'analyse en HTML, en utilisant uniquement "
        "les balises <h3>, <p>, <ul>, <li>, <strong> (aucune autre "
        "balise, aucun style inline, aucun script)."
    )

    try:
        resp = requests.post(
            ANTHROPIC_API_URL,
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json={
                "model": ANTHROPIC_MODEL_ANALYSIS,
                "max_tokens": 16000,
                "system": FINANCIAL_ANALYSIS_SYSTEM_PROMPT,
                "thinking": {"type": "adaptive"},
                # effort "medium" (2026-10-30, audit de cout) : c'est deja le
                # defaut d'Opus 5.5 -- "high" ici etait un reste de l'epoque
                # Opus 5 (dont le defaut etait "high"), jamais re-ajuste au
                # changement de modele. Les courbes mesurees par Anthropic
                # sont quasi plates sur ce type de tache (synthese a partir
                # de ratios/actus deja calcules, pas de raisonnement agentique
                # a plusieurs etapes) -- "high" ajoutait du cout sans gain
                # mesurable attendu.
                "output_config": {"effort": "medium"},
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=120,
        )
        resp.raise_for_status()
        data = resp.json()
        usage = data.get("usage", {})
        _record_all_indices_ai_usage(ANTHROPIC_MODEL_ANALYSIS, usage.get("input_tokens", 0), usage.get("output_tokens", 0))
        if ticker is not None:
            _record_ticker_generated(ticker)
        text_block = next(
            (b["text"] for b in data["content"] if b.get("type") == "text"), None
        )
        if text_block is None:
            return None
        text = text_block.strip()
        if text.startswith("```"):
            text = text.strip("`")
            if "\n" in text:
                text = text.split("\n", 1)[1]
        parsed = json.loads(text)
        return parsed.get("analysis_html")
    except Exception as e:
        # Avant, cette exception était avalée en silence — une vraie panne
        # (ex : crédit API Anthropic épuisé, trouvé en diagnostic) restait
        # invisible indéfiniment pour toute entreprise sans analyse à
        # reprendre par carry-forward. Même style de log que
        # fetch_news/build_company_entry pour les autres échecs "doux".
        # Le corps de la réponse est loggé en plus du message d'exception
        # générique (ex. "400 Client Error: Bad Request for url: ...") qui,
        # seul, ne dit pas POURQUOI la requête a été rejetée — trouvé
        # insuffisant lors du diagnostic de l'échec massif à l'ajout du
        # Nasdaq-100 (104 échecs identiques, cause réelle invisible sans ça).
        body = getattr(getattr(e, "response", None), "text", None)
        # sys.stderr (2026-10-30, Task 5) : depuis que generate_one() en fait
        # un outil CLI (--generate-one) dont le seul stdout legitime est le
        # json.dumps(...) final lu par la route FastAPI (Task 6), ce print
        # doit rester hors de stdout -- avant cette tache, personne ne
        # dependait du stdout de cette fonction etant "propre".
        print(f"Erreur génération analyse financière pour {company_name} : {e}"
              + (f" — réponse API : {body[:500]}" if body else ""), file=sys.stderr)
        return None


OUTPUT_JSON_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "docs", "indices.json"
)

INDICES_CHECKPOINT_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "indices_score_checkpoint.json"
)
# Cadence de sauvegarde du checkpoint dans la boucle de main() -- alignee sur
# celle du log de progression existant (voir "Progression :" plus bas) :
# perdre au plus 100 entreprises de travail sur un crash, pas tout le run
# (incident 2026-12-02 : OOM-kill du service runner self-hosted a 2900/3510
# apres 9h11 -- tout etait reparti de zero au run suivant, API Yahoo/Google
# News re-sollicitees pour rien pendant encore 9h).
INDICES_CHECKPOINT_INTERVAL = 100


def _indices_checkpoint_signature(target_markets: set[str] | None) -> list | None:
    """Cle de correspondance du checkpoint : None (univers complet) ou la
    liste triee du sous-ensemble de marches demande -- deux checkpoints de
    perimetres differents ne doivent jamais se melanger (ex. le creneau
    "TSX60,ASX200,RUSSELL2000" de 11h17 ne doit pas reprendre le checkpoint
    laisse par le creneau legacy de 5h17, ni l'inverse)."""
    return sorted(target_markets) if target_markets else None


def _load_indices_checkpoint(target_markets: set[str] | None) -> tuple[list, set]:
    """Reprend un run precedent du MEME jour et du MEME perimetre de marches
    si un checkpoint existe. Un checkpoint d'un autre jour ou d'un autre
    perimetre est ignore (retour vide) plutot que de fausser un run legitime :
    la fraicheur des donnees prime sur la reprise -- sans ce garde-fou, un
    run du lendemain reprendrait a tort hier et ne rafraichirait plus rien."""
    try:
        with open(INDICES_CHECKPOINT_PATH, "r", encoding="utf-8") as fh:
            checkpoint = json.load(fh)
    except Exception:
        return [], set()
    if (
        checkpoint.get("date") != date.today().isoformat()
        or checkpoint.get("target_markets") != _indices_checkpoint_signature(target_markets)
    ):
        return [], set()
    companies = checkpoint.get("companies", [])
    return companies, {c["ticker"] for c in companies}


def _save_indices_checkpoint(companies: list, target_markets: set[str] | None) -> None:
    """Ecriture atomique (fichier temporaire + os.replace) : un crash EN
    COURS d'ecriture ne doit jamais laisser un checkpoint tronque derriere
    lui (_load_indices_checkpoint degraderait silencieusement vers un run
    sans reprise sur un JSON invalide -- sans danger, mais evitable)."""
    payload = {
        "date": date.today().isoformat(),
        "target_markets": _indices_checkpoint_signature(target_markets),
        "companies": companies,
    }
    tmp_path = INDICES_CHECKPOINT_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
    os.replace(tmp_path, INDICES_CHECKPOINT_PATH)


def _clear_indices_checkpoint() -> None:
    """Supprime le checkpoint apres un run complet et publie avec succes --
    sinon le PROCHAIN run (meme perimetre, meme jour) reprendrait a tort sur
    un univers deja fini et ne rafraichirait plus rien."""
    try:
        os.remove(INDICES_CHECKPOINT_PATH)
    except FileNotFoundError:
        pass


INDICES_HISTORY_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "indices_history.json"
)
HISTORY_RETENTION_DAYS = 730  # ~2 ans -- rétention par date calendaire, pas
                               # par nombre d'écritures (audit Minor #4) :
                               # le workflow tourne parfois plusieurs fois
                               # par jour (runs manuels de vérification),
                               # donc garder "les 730 dernières entrées"
                               # couvrait en réalité moins d'un an, pas ~2
                               # ans comme annoncé.

SIGNAL_TRACKING_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "docs", "signal_tracking.json"
)

NIKKEI_HANGSENG_PRICE_HISTORY_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "docs", "nikkei_hangseng_price_history.json"
)
# Même rétention qu'indices_history.json — mais publié dans docs/ (pas à
# la racine) pour être récupérable côté frontend : point de départ pour
# un futur graphique par entreprise (TradingView n'a pas de données
# fiables sur ces deux places, voir NO_RELIABLE_COMPANY_TV_DATA dans
# docs/company_quote_widget.js). Limité à ces deux indices pour l'instant
# — les autres ont déjà un graphique TradingView fonctionnel, pas besoin
# d'accumuler un historique de prix pour eux.
NIKKEI_HANGSENG_HISTORY_RETENTION_DAYS = 730  # même correctif que
                                                # HISTORY_RETENTION_DAYS,
                                                # rétention par date plutôt
                                                # que par nombre d'écritures
                                                # (audit Minor #4) -- nom
                                                # distinct de
                                                # PRICE_HISTORY_RETENTION_DAYS
                                                # (docs/price_history.json,
                                                # fichier différent, 6 ans)
PRICE_HISTORY_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "docs", "price_history.json")
PRICE_HISTORY_RECENT_DAYS = 30  # entrees quotidiennes dans cette fenetre
PRICE_HISTORY_RETENTION_DAYS = 2190  # 6 ans, au-dela l'entree la plus ancienne est supprimee

DIVIDEND_HISTORY_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "docs", "dividend_history.json"
)


def load_dividend_history(path=DIVIDEND_HISTORY_PATH) -> list[dict]:
    """Meme contrat que load_price_history : [] si le fichier est absent
    ou corrompu, jamais d'exception."""
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError:
        return []


def update_dividend_history(new_entries: list[dict], path=DIVIDEND_HISTORY_PATH) -> list[dict]:
    """Ajoute `new_entries` ({date, ticker, amount}) a l'historique deja
    accumule, deduplique par (ticker, date) -- en cas de doublon, la
    derniere valeur de new_entries l'emporte (une re-recuperation yfinance
    plus recente est preferee a l'ancienne, meme motif que le reste du
    pipeline qui fait toujours confiance a la donnee la plus fraiche).
    Pas de downsampling ni de fenetre de retention (voir spec §3.3).
    Degrade toujours vers [] sur erreur, ne fait jamais echouer main()."""
    try:
        history = load_dividend_history(path)
        by_key = {(e["ticker"], e["date"]): e for e in history}
        for entry in new_entries:
            by_key[(entry["ticker"], entry["date"])] = entry
        merged = sorted(by_key.values(), key=lambda e: (e["ticker"], e["date"]))
        rounded = [{**entry, "amount": round(entry["amount"], 4)} for entry in merged]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(rounded, fh, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        return rounded
    except Exception as e:
        print(f"Erreur historique de dividendes : {e}")
        return []


def _downsample_price_entries(entries: list[dict], today) -> list[dict]:
    """Regle de densite/retention pour docs/price_history.json (spec 3.3),
    reappliquee integralement a chaque run, jamais dependante d'un etat
    "deja downsample". Dedoublonne par date dans les PRICE_HISTORY_RECENT_DAYS
    derniers jours (une entree par jour), reduit a une entree par semaine
    ISO (la plus recente) au-dela, tronque a PRICE_HISTORY_RETENTION_DAYS.
    Idempotente : `entries` peut contenir un seul point du jour ou tout
    l'historique disponible, le resultat est le meme au global pres."""
    cutoff_recent = today - timedelta(days=PRICE_HISTORY_RECENT_DAYS)
    cutoff_retention = today - timedelta(days=PRICE_HISTORY_RETENTION_DAYS)
    recent_by_date: dict[str, dict] = {}
    older_by_week: dict[tuple, dict] = {}
    for entry in entries:
        entry_date = datetime.strptime(entry["date"], "%Y-%m-%d").date()
        if entry_date < cutoff_retention:
            continue
        if entry_date >= cutoff_recent:
            recent_by_date[entry["date"]] = entry
            continue
        week_key = entry_date.isocalendar()[:2]
        existing = older_by_week.get(week_key)
        if existing is None or entry["date"] > existing["date"]:
            older_by_week[week_key] = entry
    result = list(older_by_week.values()) + list(recent_by_date.values())
    result.sort(key=lambda e: e["date"])
    return result


def load_price_history(path=PRICE_HISTORY_PATH) -> list[dict]:
    """Meme contrat que load_nikkei_hangseng_price_history : [] si le
    fichier est absent ou corrompu, jamais d'exception."""
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError:
        return []


def update_price_history(new_entries: list[dict], path=PRICE_HISTORY_PATH, today=None) -> list[dict]:
    """Ajoute `new_entries` ({date, ticker, price}) a l'historique deja
    accumule, retrimme chaque ticker independamment via
    _downsample_price_entries (voir sa note d'idempotence), puis ecrit
    le resultat. Degrade toujours vers [] sur erreur (fichier illisible,
    NaN detecte par allow_nan=False...), ne fait jamais echouer main()."""
    today = today or datetime.today().date()
    try:
        history = load_price_history(path)
        history.extend(new_entries)
        by_ticker: dict[str, list[dict]] = {}
        for entry in history:
            by_ticker.setdefault(entry["ticker"], []).append(entry)
        trimmed = []
        for ticker_entries in by_ticker.values():
            trimmed.extend(_downsample_price_entries(ticker_entries, today))
        # Arrondi a 4 decimales + separateurs compacts (pas d'indent) :
        # la precision flottante brute de yfinance (jusqu'a 17 chiffres) et
        # l'indentation gonflaient ce fichier vers 20+ Mo en regime permanent
        # (720 tickers x ~329 points apres downsampling) — bien au-dela de
        # la contrainte de taille visee par la spec. Aucun consommateur
        # (docs/portfolio.js) n'a besoin de plus de 4 decimales.
        rounded = [{**entry, "price": round(entry["price"], 4)} for entry in trimmed]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(rounded, fh, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        return rounded
    except Exception as e:
        print(f"Erreur historique de prix : {e}")
        return []


# Meme retention que docs/price_history.json (voir update_price_history) :
# ce fichier sert la routine IA hebdomadaire (actualite + contexte + volume),
# pas un affichage grand public, mais la densite recente importe autant
# (ratio volume semaine courante vs moyenne des semaines precedentes).
VOLUME_HISTORY_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "docs", "volume_history.json")


def _downsample_volume_entries(entries: list[dict], today) -> list[dict]:
    """Meme regle que _downsample_price_entries, champ "volume" au lieu
    de "price" — voir sa docstring pour le detail du downsampling."""
    cutoff_recent = today - timedelta(days=PRICE_HISTORY_RECENT_DAYS)
    cutoff_retention = today - timedelta(days=PRICE_HISTORY_RETENTION_DAYS)
    recent_by_date: dict[str, dict] = {}
    older_by_week: dict[tuple, dict] = {}
    for entry in entries:
        entry_date = datetime.strptime(entry["date"], "%Y-%m-%d").date()
        if entry_date < cutoff_retention:
            continue
        if entry_date >= cutoff_recent:
            recent_by_date[entry["date"]] = entry
            continue
        week_key = entry_date.isocalendar()[:2]
        existing = older_by_week.get(week_key)
        if existing is None or entry["date"] > existing["date"]:
            older_by_week[week_key] = entry
    result = list(older_by_week.values()) + list(recent_by_date.values())
    result.sort(key=lambda e: e["date"])
    return result


def load_volume_history(path=VOLUME_HISTORY_PATH) -> list[dict]:
    """Meme contrat que load_price_history : [] si le fichier est absent
    ou corrompu, jamais d'exception."""
    if not os.path.exists(path):
        return []
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError:
        return []


def update_volume_history(new_entries: list[dict], path=VOLUME_HISTORY_PATH, today=None) -> list[dict]:
    """Meme logique que update_price_history (voir sa docstring), champ
    "volume" au lieu de "price". Arrondi a l'entier : le volume n'a pas
    besoin de decimales et un entier reduit encore la taille du fichier."""
    today = today or datetime.today().date()
    try:
        history = load_volume_history(path)
        history.extend(new_entries)
        by_ticker: dict[str, list[dict]] = {}
        for entry in history:
            by_ticker.setdefault(entry["ticker"], []).append(entry)
        trimmed = []
        for ticker_entries in by_ticker.values():
            trimmed.extend(_downsample_volume_entries(ticker_entries, today))
        rounded = [{**entry, "volume": round(entry["volume"])} for entry in trimmed]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(rounded, fh, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        return rounded
    except Exception as e:
        print(f"Erreur historique de volume : {e}")
        return []


# Indices utilisés comme benchmark de chaque position (voir "index" sur
# chaque société — CAC40/DAX) : tickers yfinance correspondants.
INDEX_YFINANCE_TICKERS = {
    "CAC40": "^FCHI", "DAX": "^GDAXI", "NASDAQ": "^NDX", "DOW": "^DJI",
    "FTSE": "^FTSE", "SMI": "^SSMI", "IBEX35": "^IBEX", "FTSEMIB": "FTSEMIB.MI",
    "NIKKEI225": "^N225", "HANGSENG": "^HSI", "EUROSTOXX50": "^STOXX50E", "SBF120": "^SBF120",
    # Pas de ticker Yahoo pour l'AEX All-Share : l'AEX (25 valeurs) sert de proxy.
    "AEXALL": "^AEX", "SP500": "^GSPC",
    # Benchmarks ETF (voir etf_catalog.py, "benchmark_name"/"benchmark_ticker",
    # vérifiés le 2026-11-12). Attention : les clés de ce dict ne suivent PAS
    # une convention unique — un mix de codes courts hérités (SP500, NASDAQ,
    # CAC40, EUROSTOXX50…, pré-existants, réutilisés tels quels par les
    # entrées etf_catalog.py dont benchmark_name est "S&P 500"/"Nasdaq-100"/
    # "CAC 40"/"Euro Stoxx 50") et de benchmark_name complets pour les clés
    # ajoutées ici qui n'avaient pas encore d'équivalent (MSCI World, MSCI
    # Emerging Markets, MSCI Europe, MSCI EMU, TOPIX, Or…). Un futur lookup
    # qui joint sur ce dict ne doit donc jamais dériver sa clé depuis
    # benchmark_name (`INDEX_YFINANCE_TICKERS[entry["benchmark_name"]]` casse
    # pour S&P 500/Nasdaq-100/CAC 40/Euro Stoxx 50) — utiliser
    # directement entry["benchmark_ticker"] à la place, déjà le bon ticker
    # yfinance dans tous les cas.
    "MSCI World": "^990100-USD-STRD",
    # Proxy : iShares MSCI Emerging Markets ETF (USD) -- l'indice lui-même
    # (^891800-USD-STRD) existe sur Yahoo mais sans historique exploitable.
    "MSCI Emerging Markets": "EEM",
    "MSCI Europe": "^990500-EUR-STRD",
    # Proxy : NEXT FUNDS TOPIX ETF (Tokyo, JPY) -- pas de ticker Yahoo pour
    # l'indice TOPIX lui-même.
    "TOPIX": "1306.T",
    # Proxy : iShares Core MSCI EMU UCITS ETF EUR (Acc), Xetra -- pas de
    # ticker Yahoo pour l'indice MSCI EMU lui-même.
    "MSCI EMU": "SXR7.DE",
    # Proxy : future or COMEX (USD) -- pas de ticker Yahoo pour le fixing
    # LBMA lui-même.
    "Or (LBMA Gold Price PM, USD)": "GC=F",
    # Pas de ticker Yahoo pour les indices sectoriels STOXX Europe 600 :
    # proxy = l'ETF iShares (DE) en EUR sur Xetra qui suit le même indice.
    "STOXX Europe 600 Health Care": "EXV4.DE",
    "STOXX Europe 600 Technology": "EXV3.DE",
    "STOXX Europe 600 Banks": "EXV1.DE",
    "STOXX Europe 600": "^STOXX",
    "Russell 2000": "^RUT",
    # Benchmarks de l'extension ETF du 2026-11-13 (voir etf_catalog.py) --
    # même convention de clé que ci-dessus (benchmark_name complet).
    "MSCI Japan IMI": "EWJ",
    "MSCI ACWI": "ACWI",
    "MSCI World ex USA": "IEFA",
    "MSCI Pacific ex Japan": "EPP",
    "MSCI USA": "MLRG",
    "MSCI China": "MCHI",
    "STOXX Europe 600 Basic Resources": "EXV6.DE",
    "STOXX Europe 600 Industrials": "EXH4.DE",
    "STOXX Europe 600 Insurance": "EXH5.DE",
    "STOXX Europe 600 Telecommunications": "EXV2.DE",
    "STOXX Europe 600 Utilities": "EXH9.DE",
    "STOXX Europe 600 Energy Screened+": "EXH1.DE",
    "STOXX Europe 600 Industry Consumer Staples 30-15": "EXH3.DE",
    "STOXX Europe 600 Food & Beverage": "SC03.DE",
    "STOXX Europe 600 Real Estate": "EPRE.PA",
    "S&P Euro High Yield Dividend Aristocrats": "EXSG.DE",
    "Solactive Eurozone Government Bond Index": "IEGA.AS",
    "Bloomberg Euro Aggregate Corporate Bond Index": "IEAC.AS",
    "ICE US Treasury 7-10 Year (EUR Hedged) Index": "IEF",
    "Bloomberg Global Aggregate Bond Index (EUR Hedged)": "AGGG.L",
    "LBMA Silver Price": "SI=F",
    "Bloomberg Commodity Total Return Index": "DBC",
    "WisdomTree Europe Infrastructure UCITS Index (NTR)": "IGF",
    "MSCI ACWI IMI Water Custom Index": "CGW",
    "MSCI Europe Small Cap": "XXSC.DE",
    "S&P MidCap 400": "MDY",
    # Benchmarks des nouveaux indices actions du 2026-11-14 (clés courtes,
    # même convention que CAC40/DAX/NASDAQ... en tête de ce dict).
    # TSX60 : ^GSPTSE est le S&P/TSX COMPOSITE (pas le TSX 60 lui-même,
    # qui n'a pas de ticker Yahoo direct) -- proxy large déjà documenté
    # comme limite assumée pour d'autres indices de ce dict (TOPIX,
    # MSCI EMU...). ASX200 : ^AXJO est le vrai S&P/ASX 200, pas un proxy.
    "TSX60": "^GSPTSE", "ASX200": "^AXJO", "RUSSELL2000": "^RUT",
}
SIGNAL_STOP_LOSS_PCT = -20.0     # % perte déclenchant une clôture anticipée
SIGNAL_SHADOW_DELAY_MONTHS = 6   # délai max avant clôture forcée du signal
                                  # ET date du benchmark "tenir 6 mois pleins"
                                  # (même valeur, volontairement — voir
                                  # docs/superpowers/specs/2026-09-08-signal-performance-tracking-design.md)


def load_signal_tracking() -> list[dict]:
    """Positions de suivi des signaux (ouvertes et clôturées). [] si le
    fichier n'existe pas encore ou est corrompu — jamais d'exception."""
    if not os.path.exists(SIGNAL_TRACKING_PATH):
        return []
    try:
        with open(SIGNAL_TRACKING_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        return data.get("positions", [])
    except (json.JSONDecodeError, AttributeError):
        return []


def save_signal_tracking(positions: list[dict]) -> None:
    """Écrit docs/signal_tracking.json — même dossier que docs/indices.json
    (servi statiquement au frontend), pas indices_history.json (racine,
    non servi)."""
    os.makedirs(os.path.dirname(SIGNAL_TRACKING_PATH), exist_ok=True)
    with open(SIGNAL_TRACKING_PATH, "w", encoding="utf-8") as fh:
        json.dump({"positions": positions}, fh, ensure_ascii=False, indent=2, allow_nan=False)


def fetch_index_prices() -> dict:
    """Niveau du jour de chaque indice suivi (voir INDEX_YFINANCE_TICKERS)
    — utilisé comme benchmark des positions de suivi des signaux. Une clé
    à None si son fetch échoue individuellement, ou si yfinance n'est pas
    installé — ne fait jamais échouer les autres indices ni lever
    d'exception."""
    if yf is None:
        return {index_key: None for index_key in INDEX_YFINANCE_TICKERS}
    prices = {}
    for index_key, yf_ticker in INDEX_YFINANCE_TICKERS.items():
        try:
            history = yf.Ticker(yf_ticker).history(period="5d")["Close"]
            price = float(history.iloc[-1]) if len(history) else None
            prices[index_key] = None if _is_missing(price) else price
        except Exception:
            prices[index_key] = None
    return prices


def fetch_index_price_history() -> list[dict]:
    """Historique complet (period='6y') du niveau de chaque indice
    benchmark suivi (INDEX_YFINANCE_TICKERS) — alimente la courbe de
    comparaison du portefeuille (docs/price_history.json). Distinct de
    fetch_index_prices() qui ne renvoie qu'un instantane du jour (5
    jours) pour index_price_at_entry — ne pas fusionner les deux, cette
    derniere a un contrat different pour ses appelants existants. Une
    liste vide par indice dont le fetch echoue individuellement, ou []
    si yfinance n'est pas installe — ne fait jamais echouer les autres
    indices ni lever d'exception."""
    if yf is None:
        return []
    entries = []
    for yf_ticker in INDEX_YFINANCE_TICKERS.values():
        try:
            history = yf.Ticker(yf_ticker).history(period="6y")["Close"].dropna()
            entries.extend(
                {"date": idx.strftime("%Y-%m-%d"), "ticker": yf_ticker, "price": float(val)}
                for idx, val in history.items()
            )
        except Exception:
            continue
    return entries


def _current_methodology_version() -> str | None:
    """SHA du commit déployé au moment de l'ouverture d'une position
    (audit I9, volet 1) : GITHUB_SHA est une variable d'environnement
    standard, toujours présente sur un run GitHub Actions (pas besoin de
    la déclarer explicitement dans le workflow) — None en dehors de CI
    (tests locaux), dégradation attendue plutôt qu'une erreur. Permet de
    savoir a posteriori si une position a été ouverte avant ou après un
    correctif de méthodologie donné, sans quoi une analyse de performance
    agrégée mélangerait silencieusement des positions sélectionnées sous
    des règles de scoring différentes (13 correctifs de méthodologie en
    une seule journée le 2026-09-24, C1-C6/I1-I8)."""
    return os.environ.get("GITHUB_SHA")


def _open_new_signal_positions(
    positions: list[dict], newly_triggered_entree: list[dict],
    index_prices: dict, today: str,
) -> list[dict]:
    """Ouvre une position pour chaque société dont le signal "entree"
    vient d'apparaître aujourd'hui (newly_triggered_entree, déjà calculé
    par _attach_alerts_and_update_history) — sauf si une position est
    déjà "open" sur ce ticker (une seule à la fois). Modifie et renvoie
    `positions`."""
    open_tickers = {p["ticker"] for p in positions if p["status"] == "open"}
    shadow_close_date = (
        datetime.strptime(today, "%Y-%m-%d").date()
        + relativedelta(months=SIGNAL_SHADOW_DELAY_MONTHS)
    ).strftime("%Y-%m-%d")
    methodology_version = _current_methodology_version()
    for company in newly_triggered_entree:
        ticker = company["ticker"]
        if ticker in open_tickers:
            continue
        if _is_missing(company.get("current_price")) or _is_missing(company.get("exit_price")):
            continue
        if company["index"] not in INDEX_YFINANCE_TICKERS:
            print(f"Avertissement : pas de benchmark indice pour '{company['index']}' (ticker {ticker}) — position suivie sans comparaison à l'indice.")
        positions.append({
            "id": f"{ticker}-{today}",
            "ticker": ticker,
            "name": company["name"],
            "index": company["index"],
            "status": "open",
            "entry_date": today,
            "entry_price": company["current_price"],
            "target_exit_price": company["exit_price"],
            "index_price_at_entry": index_prices.get(company["index"]),
            "methodology_version": methodology_version,
            "close_date": None,
            "close_price": None,
            "close_reason": None,
            "return_pct": None,
            "index_price_at_close": None,
            "index_return_pct": None,
            "shadow_close_date": shadow_close_date,
            "shadow_resolved": False,
            "shadow_price": None,
            "shadow_return_pct": None,
        })
        open_tickers.add(ticker)
    return positions


def _close_eligible_positions(
    positions: list[dict], companies_by_ticker: dict, index_prices: dict, today: str,
    roster_tickers: set[str] | None = None,
) -> list[dict]:
    """Clôture toute position "open" dont une condition est remplie —
    stop-loss (SIGNAL_STOP_LOSS_PCT) -> objectif atteint -> délai max,
    dans cet ordre de priorité. Une position dont le ticker n'est plus
    dans companies_by_ticker sans current_price est laissée intacte
    plutôt que clôturée sur une donnée périmée -- SAUF si `roster_tickers`
    est fourni et que le ticker n'y figure plus DU TOUT (audit I9, volet
    2) : contrairement à un simple raté de fetch ce run-là (transitoire,
    le ticker reste dans le roster), un ticker retiré du roster (révision
    d'indice, ex. Hang Seng 2026-09) ne reviendra jamais dans
    companies_by_ticker -- sans ce garde, la position restait bloquée
    "open" indéfiniment, sans jamais pouvoir se clôturer ni résoudre son
    benchmark fantôme, polluant silencieusement les statistiques de
    performance. Clôturée avec close_reason="ticker_retire_indice",
    close_price/return_pct=None (donnée finale non mesurable) plutôt que
    d'inventer un chiffre. `roster_tickers=None` (défaut, appelants
    existants) ne change rien au comportement d'avant ce correctif."""
    today_date = datetime.strptime(today, "%Y-%m-%d").date()
    for position in positions:
        if position["status"] != "open":
            continue
        company = companies_by_ticker.get(position["ticker"])
        if company is None or _is_missing(company.get("current_price")):
            if (
                company is None and roster_tickers is not None
                and position["ticker"] not in roster_tickers
            ):
                position["status"] = "closed"
                position["close_date"] = today
                position["close_reason"] = "ticker_retire_indice"
                position["shadow_resolved"] = True
            continue
        current_price = company["current_price"]
        entry_price = position["entry_price"]

        close_reason = None
        if current_price <= entry_price * (1 + SIGNAL_STOP_LOSS_PCT / 100):
            close_reason = "stop_loss"
        elif current_price >= position["target_exit_price"]:
            close_reason = "objectif_atteint"
        elif today_date >= datetime.strptime(position["shadow_close_date"], "%Y-%m-%d").date():
            close_reason = "delai_max"
        if close_reason is None:
            continue

        position["status"] = "closed"
        position["close_date"] = today
        position["close_price"] = current_price
        position["close_reason"] = close_reason
        position["return_pct"] = (current_price - entry_price) / entry_price * 100

        index_price_at_close = index_prices.get(position["index"])
        position["index_price_at_close"] = index_price_at_close
        index_price_at_entry = position["index_price_at_entry"]
        if index_price_at_close is not None and index_price_at_entry:
            position["index_return_pct"] = (
                (index_price_at_close - index_price_at_entry) / index_price_at_entry * 100
            )

        if close_reason == "delai_max":
            # La date fantôme est la même que le délai max (voir
            # SIGNAL_SHADOW_DELAY_MONTHS) : résolue tout de suite plutôt
            # que d'attendre un jour de plus pour rien.
            position["shadow_resolved"] = True
            position["shadow_price"] = current_price
            position["shadow_return_pct"] = position["return_pct"]
    return positions


def _resolve_pending_shadow_benchmarks(
    positions: list[dict], companies_by_ticker: dict, today: str,
) -> list[dict]:
    """Résout le benchmark "tenir les 6 mois pleins" pour toute position
    (ouverte OU déjà clôturée — les deux cycles de vie sont indépendants)
    dont la date fantôme est atteinte et pas encore résolue. Laisse en
    attente (retenté le jour suivant) si le ticker n'a pas de cours
    disponible aujourd'hui — jamais d'exception."""
    today_date = datetime.strptime(today, "%Y-%m-%d").date()
    for position in positions:
        if position["shadow_resolved"]:
            continue
        shadow_date = datetime.strptime(position["shadow_close_date"], "%Y-%m-%d").date()
        if today_date < shadow_date:
            continue
        company = companies_by_ticker.get(position["ticker"])
        if company is None or _is_missing(company.get("current_price")):
            continue
        shadow_price = company["current_price"]
        position["shadow_price"] = shadow_price
        position["shadow_return_pct"] = (
            (shadow_price - position["entry_price"]) / position["entry_price"] * 100
        )
        position["shadow_resolved"] = True
    return positions


# Indices scorés mais jamais suivis en paper-trading : leurs signaux
# n'entrent ni dans le bilan ni dans le périmètre du bot (voir ibkr_bot/signals.py).
INDICES_HORS_SUIVI_PAPIER = {"EUROSTOXX50", "SBF120", "AEXALL", "SP500"}


def update_signal_tracking(companies: list[dict], newly_triggered_entree: list[dict]) -> list[dict]:
    """Met à jour docs/signal_tracking.json : ouvre les nouvelles
    positions du jour (à partir de newly_triggered_entree, déjà calculé
    par _attach_alerts_and_update_history — pas re-détecté ici), clôture
    celles éligibles, résout les benchmarks fantômes arrivés à échéance,
    sauvegarde. Dégrade toujours vers [] en cas d'erreur — ne fait jamais
    échouer main(). Renvoie la liste des positions (utile aux tests/logs)."""
    try:
        positions = load_signal_tracking()
        companies_by_ticker = {c["ticker"]: c for c in companies}
        newly_triggered_entree = [
            c for c in newly_triggered_entree if c.get("index") not in INDICES_HORS_SUIVI_PAPIER
        ]
        index_prices = fetch_index_prices()
        today = datetime.today().strftime("%Y-%m-%d")

        roster_tickers = {c["ticker"] for c in COMPANIES}
        positions = _open_new_signal_positions(positions, newly_triggered_entree, index_prices, today)
        positions = _close_eligible_positions(positions, companies_by_ticker, index_prices, today, roster_tickers)
        positions = _resolve_pending_shadow_benchmarks(positions, companies_by_ticker, today)

        save_signal_tracking(positions)
        return positions
    except Exception as e:
        print(f"Erreur suivi de performance des signaux : {e}")
        return []


def load_nikkei_hangseng_price_history(path=NIKKEI_HANGSENG_PRICE_HISTORY_PATH) -> list[dict]:
    """Historique de prix quotidien des entreprises Nikkei 225/Hang Seng.
    [] si le fichier n'existe pas encore ou est corrompu — jamais
    d'exception."""
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        try:
            return json.load(fh)
        except json.JSONDecodeError:
            return []


def update_nikkei_hangseng_price_history(
    companies: list[dict], path=NIKKEI_HANGSENG_PRICE_HISTORY_PATH
) -> list[dict]:
    """Ajoute une entrée du jour par entreprise Nikkei 225/Hang Seng dont
    le cours est disponible (_is_missing exclut None/NaN — comme pour
    signal_tracking.json, ce fichier n'est jamais régénéré à partir de
    zéro, seulement complété, donc un NaN écrit ici resterait invalide
    pour toujours), puis retrimme aux NIKKEI_HANGSENG_HISTORY_RETENTION_DAYS
    derniers jours calendaires -- pas les N dernières écritures (même
    correctif qu'append_indices_history, audit Minor #4 : le workflow
    tourne parfois plusieurs fois par jour, une rétention par nombre
    d'écritures couvre alors moins que prévu). Exclut aussi tout ticker
    qui n'est plus dans NIKKEI225_COMPANIES/HANGSENG_COMPANIES (révision
    d'indice) -- sans ça son historique reste figé indéfiniment dans le
    fichier, jamais nettoyé faute de nouvelles écritures pour le retrimer.
    Dégrade toujours vers [] en cas d'erreur — ne fait jamais échouer
    main()."""
    try:
        today_str = datetime.today().strftime("%Y-%m-%d")
        new_entries = [
            {"date": today_str, "ticker": c["ticker"], "price": c["current_price"]}
            for c in companies
            if c.get("index") in ("NIKKEI225", "HANGSENG") and not _is_missing(c.get("current_price"))
        ]
        history = load_nikkei_hangseng_price_history(path)
        history.extend(new_entries)
        roster_tickers = {c["ticker"] for c in NIKKEI225_COMPANIES + HANGSENG_COMPANIES}
        cutoff = (
            datetime.today().date() - timedelta(days=NIKKEI_HANGSENG_HISTORY_RETENTION_DAYS)
        ).strftime("%Y-%m-%d")
        trimmed = [
            e for e in history
            if e.get("ticker") in roster_tickers and e.get("date", "") >= cutoff
        ]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(trimmed, fh, ensure_ascii=False, indent=2, allow_nan=False)
        return trimmed
    except Exception as e:
        print(f"Erreur historique de prix Nikkei/Hang Seng : {e}")
        return []


def load_indices_history(path=INDICES_HISTORY_PATH) -> list[dict]:
    """Historique quotidien du score composite par entreprise. []  si le
    fichier n'existe pas encore ou est corrompu — jamais d'exception."""
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        try:
            return json.load(fh)
        except json.JSONDecodeError:
            return []


def append_indices_history(entries: list[dict], path=INDICES_HISTORY_PATH) -> list[dict]:
    """Ajoute les entrées du jour (une par entreprise) et retrimme aux
    HISTORY_RETENTION_DAYS derniers jours calendaires -- pas les N
    dernières écritures (audit Minor #4) : le workflow tourne parfois
    plusieurs fois par jour (runs manuels de vérification), donc garder
    "les 730 dernières entrées" par ticker couvrait en réalité moins
    d'un an, pas ~2 ans comme annoncé. Exclut aussi tout ticker qui n'est
    plus dans COMPANIES (révision d'indice, ex. Hang Seng 2026-09) --
    sans ça son historique reste figé indéfiniment dans le fichier,
    jamais nettoyé faute de nouvelles écritures pour le retrimer (même
    correctif que la clôture des positions orphelines de
    signal_tracking.json, audit I9)."""
    history = load_indices_history(path)
    history.extend(entries)
    roster_tickers = {c["ticker"] for c in COMPANIES}
    cutoff = (datetime.today().date() - timedelta(days=HISTORY_RETENTION_DAYS)).strftime("%Y-%m-%d")
    trimmed = [
        e for e in history
        if e.get("ticker") in roster_tickers and e.get("date", "") >= cutoff
    ]
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(trimmed, fh, ensure_ascii=False, indent=2)
    return trimmed


RAPID_DROP_POINTS = 20   # même seuil que le volet Or -- valeur d'origine, jamais retunée depuis (audit I2) : le score BRUT n'a pas changé d'échelle, seul le score AFFICHÉ (percentile) a été recalibré
RAPID_DROP_DAYS = 5      # même fenêtre que le volet Or
NEAR_ENTRY_PCT = 5.0     # écart max (%) au repère d'entrée pour "conditions réunies"
HYSTERESIS_BAND = 5.0    # bande morte (points, échelle du score BRUT) pour watch/entree (audit I2) : reprend la tolérance de NEAR_ENTRY_PCT
# Plancher percentile sur l'alerte "entree" (audit 2026-10-02, critique
# n°1) : le seuil d'hysterese ci-dessus porte sur le score BRUT, qui
# filtre si peu (73-89% de chaque profil le depasse) que le score
# percentile (normalise entre profils, -100/+100, 0 = mediane) n'avait
# AUCUN role dans la decision d'ouvrir une position -- des alertes
# "entree" etaient actives sur des societes affichees "Tres fragile"
# (ex. GLE.PA, score -75). 0.0 = au moins la mediane de son profil, pas
# un seuil arbitraire plus strict -- coherent avec "entree" qui doit
# rester un signal frequent, pas reserve au dernier decile.
ENTRY_SCORE_PERCENTILE_FLOOR = 0.0


def _sentiment_factor_score(company: dict) -> float | None:
    """Score (-10/+10) du facteur "Actualité récente" déjà calculé par
    build_company_entry pour cette entreprise aujourd'hui -- archivé par
    _attach_alerts_and_update_history pour accumuler, jour après jour,
    l'historique nécessaire à un futur facteur de backtest basé sur le
    sentiment des actus (indices_history.json ne gardait jusqu'ici que le
    composite, jamais les facteurs qui y contribuent). None si le facteur
    n'est pas renseigné (ancien format, fixture de test) -- jamais une
    valeur fabriquée comme 0.0, qui se confondrait avec un vrai ton
    neutre mesuré."""
    for factor in company.get("factors") or []:
        if factor.get("name") == "Actualité récente":
            return factor.get("score")
    return None


def _last_confirmed_regime(previous_history: list[dict], band: float) -> float | None:
    """Dernière valeur `composite_raw` de l'historique (trié par date),
    strictement en dehors de la bande morte [-band, +band] -- base de
    l'hystérésis des alertes watch/entree (audit I2) : un score qui
    oscille près de 0 ne doit pas faire apparaître/disparaître une
    alerte à chaque petit mouvement, seul un franchissement confirmé
    (hors bande) vaut changement de régime. None si l'historique ne
    contient aucune valeur exploitable -- composite_raw absent
    (entrées antérieures à l'ajout de ce champ, dégradation gracieuse)
    ou toutes dans la bande morte."""
    dated = []
    for e in previous_history:
        try:
            raw = e["composite_raw"]
            date = e["date"]
        except (KeyError, TypeError):
            continue
        if raw is None:
            continue
        dated.append((date, raw))
    dated.sort(key=lambda item: item[0])
    for _date, raw in reversed(dated):
        if abs(raw) > band:
            return raw
    return None


def compute_company_alerts(
    ticker: str, composite_raw: float, current_price: float | None,
    entry_price: float | None, previous_history: list[dict],
    news_items: list[dict] | None = None, stage_label: str | None = None,
    score_recalibrated: bool = True, score: float | None = None,
) -> list[dict]:
    """Alertes de franchissement de seuil pour une entreprise, à partir de
    son propre sous-historique (déjà filtré par ticker par l'appelant).
    `composite_raw` est le score BRUT (avant recalibrage percentile,
    voir score_raw / audit I1) -- watch/risque/entree se basent tous les
    trois sur cette valeur, pas sur le score affiché : le score percentile
    est relatif au pool et bouge même quand les fondamentaux propres de la
    société n'ont pas changé, ce qui générait des alertes sans substance
    (audit I2). `news_items` est optionnel (défaut None) pour ne rien
    changer au comportement des appelants existants qui ne le fournissent
    pas. `stage_label` (voir classify_weinstein_stage, audit I8) : en
    phase "Déclin", l'alerte "entree" ne se déclenche jamais, même si le
    cours est proche du repère d'entrée et le score favorable — cohérent
    avec estimate_entry_exit_prices, qui exclut déjà le repère technique
    (MM200) en phase "Déclin" ; recommander une entrée sur un titre en
    repli confirmé contredirait cette même logique. `None` (défaut,
    comportement d'avant ce correctif) ne change rien au calcul existant.
    `score_recalibrated` (voir score_recalibrated / audit I3, défaut True
    -- rétrocompatible) : le titre de l'alerte "watch" ne parle de
    "médiane du profil" que pour un profil réellement recalibré en
    percentile ; pour un profil resté sur le score brut (trust, pool
    structurellement trop petit), 0 est un seuil neutre absolu, pas une
    médiane relative au pool (audit Minor #3).
    `score` (optionnel, audit 2026-10-02 critique n°1) : le score
    PERCENTILE recalibré de la société (company["score"], -100/+100, 0 =
    médiane du profil) -- quand `score_recalibrated` est True, l'alerte
    "entree" exige maintenant AUSSI `score >= ENTRY_SCORE_PERCENTILE_FLOOR`
    (0.0), en plus des conditions déjà existantes. `None` (défaut,
    rétrocompatible) désactive ce plancher, même comportement qu'avant ce
    correctif -- un appelant qui ne fournit pas `score` doit explicitement
    le faire pour bénéficier du garde-fou. Quand `score_recalibrated` est
    False (profil resté sur le score brut, ex. trust), ce plancher ne
    s'applique jamais : il n'y a pas de score percentile comparable.
    Ne lève jamais d'exception ; renvoie toujours au moins une alerte
    (`info` neutre si rien ne se déclenche — calculé après l'alerte
    "actu_majeure" ci-dessous, pas avant, pour ne jamais afficher "pas de
    signal actif" en même temps qu'une vraie actu majeure).

    Toute actu classée "majeure" et encore dans sa fenêtre de pertinence
    (NEWS_SENTIMENT_WINDOW_DAYS) reste dans la liste retournée à CHAQUE
    run tant qu'elle est d'actualité — cette liste alimente aussi bien le
    panneau "Alertes" que le badge affiché sur le site, qui doivent
    rester vrais tant que l'actu est pertinente, pas seulement le jour de
    sa détection. Le dédoublonnage "ne pas ré-envoyer un email pour la
    même actu" est une décision distincte, prise par l'appelant
    (_attach_alerts_and_update_history) à partir de cette même liste —
    volontairement PAS ici, pour ne pas faire disparaître l'alerte de
    l'affichage simplement parce qu'elle a déjà été mailée."""
    today_str = datetime.today().strftime("%d/%m/%Y")
    alerts = []

    last_regime = _last_confirmed_regime(previous_history, HYSTERESIS_BAND)

    if (
        last_regime is not None and last_regime <= -HYSTERESIS_BAND
        and composite_raw > HYSTERESIS_BAND
    ):
        watch_title = (
            "Score composite a franchi la médiane du profil" if score_recalibrated
            else "Score composite a franchi le seuil neutre"
        )
        alerts.append({
            "kind": "watch",
            "title": watch_title,
            "detail": "Surveillance active enclenchée pour cette entreprise.",
            "date": today_str,
        })

    cutoff = datetime.today().date() - timedelta(days=RAPID_DROP_DAYS)
    recent = []
    for e in previous_history:
        try:
            entry_date = datetime.strptime(e["date"], "%Y-%m-%d").date()
            if entry_date >= cutoff:
                recent.append(e)
        except (ValueError, KeyError, TypeError):
            # Ignore entries with malformed dates or missing "date" key
            pass
    recent_composites = []
    for e in recent:
        try:
            recent_composites.append(e["composite_raw"])
        except (KeyError, TypeError):
            # Ignore entries with a missing/malformed "composite_raw" key
            pass
    if recent_composites:
        max_recent = max(recent_composites)
        drop = composite_raw - max_recent
        if drop <= -RAPID_DROP_POINTS:
            alerts.append({
                "kind": "risque",
                "title": "Chute rapide du score composite",
                "detail": f"Repricing de {drop:+.1f} points en moins de {RAPID_DROP_DAYS} jours.",
                "date": today_str,
            })

    # Bande asymétrique (audit Minor #2, ex-abs()) : "conditions d'entrée
    # réunies" doit signifier que le cours est encore atteignable au
    # repère d'entrée ou en dessous, pas qu'il l'a déjà dépassé — avec
    # abs(), 14 des 23 alertes "entree" actives le 2026-09-24 avaient un
    # cours AU-DESSUS du repère (jusqu'à +5%), ce qui n'a pas de sens
    # pour un signal d'achat.
    near_entry = (
        current_price is not None and entry_price is not None and entry_price > 0
        and current_price <= entry_price
        and (entry_price - current_price) / entry_price * 100 < NEAR_ENTRY_PCT
    )
    score_favorable = (
        composite_raw > HYSTERESIS_BAND if abs(composite_raw) > HYSTERESIS_BAND
        else (last_regime is not None and last_regime > HYSTERESIS_BAND)
    )
    # Plancher percentile (audit 2026-10-02, critique n°1) : ne s'applique
    # que si le profil est recalibré ET qu'un score percentile a été
    # fourni -- voir le docstring du paramètre `score` ci-dessus pour le
    # choix de rétrocompatibilité.
    percentile_favorable = (
        not score_recalibrated or score is None or score >= ENTRY_SCORE_PERCENTILE_FLOOR
    )
    if score_favorable and percentile_favorable and near_entry and stage_label != "Déclin":
        alerts.append({
            "kind": "entree",
            "title": "Conditions d'entrée réunies",
            "detail": f"Score favorable, cours à moins de {NEAR_ENTRY_PCT:.0f}% du repère d'entrée.",
            "date": today_str,
        })

    # Actu majeure : indépendant du score et du prix — contrairement à
    # l'alerte "entree", un événement majeur (OPA, changement de
    # direction, avertissement sur résultats...) mérite un signal même
    # si le cours n'a pas encore bougé. Suivie par lien d'article (pas
    # par date) pour ne jamais re-notifier deux fois pour la même actu
    # tant qu'elle reste dans la fenêtre de NEWS_SENTIMENT_WINDOW_DAYS.
    news_cutoff = datetime.today().date() - timedelta(days=NEWS_SENTIMENT_WINDOW_DAYS)
    for item in (news_items or []):
        if item.get("importance") != "majeure":
            continue
        link = item.get("link")
        if not link:
            continue
        try:
            item_date = datetime.strptime(item["date"], "%Y-%m-%d").date()
        except (ValueError, TypeError, KeyError):
            continue
        if item_date < news_cutoff:
            continue
        alerts.append({
            "kind": "actu_majeure",
            "title": item.get("title") or "Actualité majeure",
            "detail": item.get("summary") or "Actualité classée comme majeure pour cette entreprise.",
            "date": today_str,
            "link": link,
        })

    if not alerts:
        alerts.append({
            "kind": "info",
            "title": "Pas de signal actif",
            "detail": "Aucune des conditions de veille, d'entrée ou de risque n'est réunie aujourd'hui.",
            "date": today_str,
        })

    return alerts

# Repli utilisé quand le WACC réel de l'entreprise (estimate_wacc, plus bas)
# n'a pas pu être calculé pour un run donné (donnée manquante : bêta, taux
# sans risque...). Voir Methodologie_Analyse_Indices.md, section
# "Coût du capital réel par entreprise (WACC)".
COST_OF_CAPITAL_PROXY = 8.0  # %

DCF_PROJECTION_YEARS = 5
DCF_GROWTH_FLOOR = -5.0      # % croissance FCF minimum projetée
DCF_GROWTH_CAP = 15.0        # % croissance FCF maximum projetée
DCF_TERMINAL_GROWTH = 2.0    # % croissance perpétuelle (valeur terminale)
DCF_MIN_DISCOUNT_SPREAD = 1.0  # points d'écart minimum entre le taux
                               # d'actualisation et DCF_TERMINAL_GROWTH, pour
                               # éviter une valeur terminale de Gordon
                               # dégénérée (négative ou déraisonnablement
                               # grande) quand un WACC calculé se retrouve
                               # trop bas (ex : taux sans risque français
                               # négatif comme en 2020, bêta faible/négatif).


def estimate_dcf_price(
    fcf: float, cagr_ebitda: float, net_debt: float, shares_outstanding: float,
    discount_rate_pct: float, risk_free_rate: float | None = None,
) -> float | None:
    """Prix par action implicite d'un DCF simplifié : projette le FCF actuel
    sur 5 ans au taux de croissance historique de l'EBITDA (plafonné entre
    -5% et +15%/an pour éviter d'extrapoler un chiffre bruité de façon
    absurde), actualise au coût du capital fourni par l'appelant (WACC de
    l'entreprise, ou COST_OF_CAPITAL_PROXY en repli), ajoute une valeur
    terminale à croissance perpétuelle plafonnée à 2% (DCF_TERMINAL_GROWTH).
    None si le FCF de départ n'est pas positif (DCF non pertinent), si le
    nombre d'actions est nul/inconnu, si le taux d'actualisation est trop
    proche/inférieur à la croissance terminale (Gordon growth dégénère vers
    une valeur négative ou déraisonnablement grande — voir
    DCF_MIN_DISCOUNT_SPREAD), ou si la valeur des capitaux propres
    implicite (valeur d'entreprise - dette nette) ressort négative (audit
    2026-09-24, constat C4) : un FCF de départ positif ne garantit pas ce
    résultat quand la dette nette est très élevée — sans ce garde, le prix
    par action affiché pouvait être négatif (cas réels : Boeing -154.96,
    Meituan -17.09, 4506.T -2422 avant ce correctif).

    `risk_free_rate` (optionnel, audit I7 volet 2) : la croissance
    perpétuelle ne peut théoriquement pas dépasser durablement le taux
    sans risque de l'économie considérée (proxy du taux de croissance
    nominal long terme) — quand fourni, la croissance terminale effective
    devient min(DCF_TERMINAL_GROWTH, risk_free_rate), plutôt que 2% fixe
    pour toutes les devises. N'a d'effet que pour les devises dont le taux
    sans risque est structurellement sous 2% (JPY, CHF notamment) ; sans
    effet pour EUR/USD/GBP, généralement au-dessus. Défaut None,
    rétrocompatible (2% fixe comme avant)."""
    effective_terminal_growth = (
        min(DCF_TERMINAL_GROWTH, risk_free_rate)
        if risk_free_rate is not None and not _is_missing(risk_free_rate)
        else DCF_TERMINAL_GROWTH
    )
    if (
        _is_missing(fcf) or fcf <= 0 or not shares_outstanding or _is_missing(net_debt)
        or _is_missing(discount_rate_pct)
        or discount_rate_pct - effective_terminal_growth < DCF_MIN_DISCOUNT_SPREAD
    ):
        return None
    growth = _clamp(cagr_ebitda, DCF_GROWTH_FLOOR, DCF_GROWTH_CAP) / 100
    discount_rate = discount_rate_pct / 100
    terminal_growth = effective_terminal_growth / 100

    pv_fcf = 0.0
    fcf_t = fcf
    for year in range(1, DCF_PROJECTION_YEARS + 1):
        fcf_t = fcf_t * (1 + growth)
        pv_fcf += fcf_t / (1 + discount_rate) ** year

    terminal_value = fcf_t * (1 + terminal_growth) / (discount_rate - terminal_growth)
    pv_terminal = terminal_value / (1 + discount_rate) ** DCF_PROJECTION_YEARS

    enterprise_value = pv_fcf + pv_terminal
    equity_value = enterprise_value - net_debt
    if equity_value <= 0:
        return None
    return equity_value / shares_outstanding


ASSET_QUALITY_FLOOR = 0.3    # décote maximale (70%) appliquée à la valeur
                              # comptable — voir estimate_asset_based_price
ASSET_QUALITY_CEILING = 3.0  # prime maximale (audit I5, profils financier/trust
                              # uniquement, allow_premium=True) — voir
                              # estimate_asset_based_price


def estimate_asset_based_price(
    equity: float, shares_outstanding: float,
    roe: float | None = None, cost_of_capital: float | None = None,
    allow_premium: bool = False,
) -> float | None:
    """Valeur comptable par action (capitaux propres / actions en
    circulation), pondérée par un facteur qualité ROE/coût du capital
    (`justified P/B` — modèle du résultat résiduel : un P/B de 1 n'est
    justifié que si ROE = coût du capital ; en dessous, la valeur
    comptable surestime la valeur économique réelle, un capital qui ne
    couvre pas son propre coût détruisant de la valeur). Repéré sur
    Volkswagen (juste valeur à 232€ pour un cours à 83€, book value très
    au-dessus du marché — restructuration en cours, FCF négatif, ROE
    faible) : sans cette pondération, la valeur comptable brute écrasait
    le DCF/multiples dans la moyenne pondérée pour les cycliques.
    `roe`/`cost_of_capital` optionnels (défaut None) pour ne rien changer
    au comportement des appelants existants qui ne les fournissent pas —
    renvoie alors la valeur comptable brute (facteur 1.0), comme avant.

    Le facteur est plafonné à 1.0 par défaut (jamais de prime au-dessus du
    book value brut — les méthodes DCF/multiples portent déjà l'upside des
    entreprises performantes DANS LA MOYENNE PONDÉRÉE) et à
    ASSET_QUALITY_FLOOR au plancher (décote jamais totale, cette
    approximation reste simplifiée). `allow_premium=True` (audit I5)
    relève ce plafond à ASSET_QUALITY_CEILING : réservé aux profils
    financier/trust, pour qui extract_ratios_financial fixe
    structurellement fcf=0.0 et current_ev_ebitda=0.0 (pas de notion
    d'EBITDA/FCF standard pour une banque) — DCF et multiples renvoient
    donc toujours None pour ces profils, cette méthode patrimoniale est
    leur SEULE source de juste valeur, et la justification du plafond à
    1.0 ("les autres méthodes portent déjà l'upside") ne tient jamais
    pour eux : un établissement dont le ROE dépasse largement son coût
    des capitaux propres voyait sa juste valeur plafonnée à sa valeur
    comptable brute, quelle que soit sa qualité réelle. None si les
    capitaux propres sont négatifs ou nuls (base non significative comme
    plancher de valorisation) ou si le nombre d'actions est nul/inconnu."""
    if not shares_outstanding or _is_missing(equity) or equity <= 0:
        return None
    book_value_per_share = equity / shares_outstanding
    if (
        roe is None or _is_missing(roe)
        or cost_of_capital is None or _is_missing(cost_of_capital) or cost_of_capital <= 0
    ):
        return book_value_per_share
    ceiling = ASSET_QUALITY_CEILING if allow_premium else 1.0
    quality_factor = _clamp(roe / cost_of_capital, ASSET_QUALITY_FLOOR, ceiling)
    return book_value_per_share * quality_factor


def estimate_multiple_based_price(
    current_price: float, current_ev_ebitda: float, avg_ev_ebitda_5y: float
) -> float | None:
    """Prix impliqué par un retour du multiple EV/EBITDA actuel à sa
    moyenne 5 ans, en supposant que le prix varie proportionnellement au
    multiple — approximation qui ignore l'effet de la dette nette fixe,
    documentée comme telle (cf. Methodologie_Analyse_Indices.md), plutôt
    que de reconstruire précisément EV et capitalisation. None si le
    multiple actuel ou moyen est nul/négatif/absent (audit 2026-09-24,
    constat C4 : `not current_ev_ebitda` ne filtrait que le zéro exact —
    un EV/EBITDA négatif produisait un ratio de retour au multiple
    négatif, donc un "prix implicite" négatif affiché à l'écran ; un
    multiple négatif, actuel ou moyen, n'est de toute façon pas
    interprétable sur cette méthode de retour à la moyenne)."""
    if (
        _is_missing(current_ev_ebitda) or current_ev_ebitda <= 0
        or _is_missing(avg_ev_ebitda_5y) or avg_ev_ebitda_5y <= 0
        or _is_missing(current_price)
    ):
        return None
    return current_price * (avg_ev_ebitda_5y / current_ev_ebitda)


# Avant : moyenne simple des 3 méthodes pour toutes les entreprises. Le DCF
# extrapole 5 ans de croissance depuis le FCF actuel — fiable pour une
# entreprise défensive aux flux prévisibles, beaucoup moins pour une
# cyclique dont le FCF peut être en haut ou en bas de cycle (repéré via
# Volkswagen : juste valeur à 494€ pour un cours à 81€, dont une partie
# tenait à ça une fois le bug sharesOutstanding corrigé). La valeur
# comptable (actif net) et le retour au multiple historique sont moins
# sensibles à ce biais. Pondère donc les 3 méthodes par le profil
# sectoriel déjà calculé (sector_risk_profile) plutôt qu'une moyenne
# identique pour toutes.
VALUATION_METHOD_WEIGHTS = {
    "defensif": {"dcf": 1.3, "asset": 0.8, "multiple": 1.0},
    "standard": {"dcf": 1.0, "asset": 1.0, "multiple": 1.0},
    "cyclique": {"dcf": 0.6, "asset": 1.2, "multiple": 1.1},
}


def estimate_fair_value(
    dcf_price: float | None, asset_price: float | None, multiple_price: float | None,
    sector_profile: str = "standard",
) -> float | None:
    """Moyenne pondérée des méthodes de valorisation disponibles (DCF,
    actif net, multiples) selon le profil sectoriel — ignore celles
    indisponibles (None), en renormalisant les poids sur celles qui
    restent ; None si aucune des 3 n'est calculable. Poids égaux (1.0)
    si `sector_profile` est inconnu, ce qui reproduit exactement l'ancien
    comportement (moyenne simple)."""
    weights = VALUATION_METHOD_WEIGHTS.get(sector_profile, VALUATION_METHOD_WEIGHTS["standard"])
    available = [
        (price, weight) for price, weight in (
            (dcf_price, weights["dcf"]),
            (asset_price, weights["asset"]),
            (multiple_price, weights["multiple"]),
        )
        if price is not None
    ]
    if not available:
        return None
    total_weight = sum(weight for _, weight in available)
    return sum(price * weight for price, weight in available) / total_weight


# --- Repères d'entrée/sortie pondérés par le risque ------------------------
#
# Avant : marge de sécurité fixe (±30% autour de la juste valeur, +20% pour
# la sortie technique) pour toutes les entreprises, quel que soit leur
# risque réel. Deux indicateurs déjà calculés (aucun nouvel appel yfinance)
# affinent maintenant ça :
# - le bêta (déjà utilisé pour le WACC) élargit ou resserre la marge de
#   sécurité proportionnellement au risque relatif au marché ;
# - la dynamique récente (écart au MM200, déjà calculé pour le facteur du
#   même nom) décale le repère technique : évite de recommander une entrée
#   sur une action en tendance baissière prononcée juste parce qu'elle est
#   sous sa MM200 (le piège classique du "couteau qui tombe"), et inversement
#   permet de suivre une tendance haussière confirmée plutôt que d'attendre
#   un retour à la MM200 qui peut ne jamais venir.

BETA_NEUTRAL = 1.0
VALUATION_MARGIN_BASE = 0.30   # marge à bêta neutre — valeur inchangée par rapport à avant
VALUATION_MARGIN_MIN = 0.15
VALUATION_MARGIN_MAX = 0.45
TECHNICAL_MARGIN_BASE = 0.20   # marge à bêta neutre — valeur inchangée par rapport à avant
TECHNICAL_MARGIN_MIN = 0.10
TECHNICAL_MARGIN_MAX = 0.30
TECHNICAL_MOMENTUM_ADJUSTMENT_MAX = 0.15   # décalage max (±15%) du repère technique


def _risk_adjusted_margin(beta: float | None, base: float, floor: float, cap: float) -> float:
    """Marge proportionnelle au bêta plutôt que fixe : une action volatile
    (bêta > 1) mérite une marge de sécurité plus large avant d'être jugée
    attractive, une action stable (bêta < 1) une marge plus resserrée.
    Repli sur la marge de base si le bêta est indisponible ou invalide."""
    if beta is None or _is_missing(beta) or beta <= 0:
        return base
    return _clamp(base * (beta / BETA_NEUTRAL), floor, cap)


def _momentum_adjustment(ecart_pct_ma200: float | None) -> float:
    """Décale le repère technique dans le sens de la tendance récente
    (même échelle que score_dynamique_recente), plafonné à ±15% — 0.0
    (aucun décalage) si l'écart à la MM200 est indisponible."""
    if ecart_pct_ma200 is None or _is_missing(ecart_pct_ma200):
        return 0.0
    return _clamp(
        ecart_pct_ma200 / PRICE_MOMENTUM_SCALE * TECHNICAL_MOMENTUM_ADJUSTMENT_MAX,
        -TECHNICAL_MOMENTUM_ADJUSTMENT_MAX, TECHNICAL_MOMENTUM_ADJUSTMENT_MAX,
    )


# Stage Analysis (Stan Weinstein, "Secrets for Profiting in Bull and
# Bear Markets") — voir docs/superpowers/specs/2026-09-23-weinstein-stage-analysis-design.md.
# Conseillée par des professionnels de la finance consultés par
# l'utilisateur, pour affiner les repères d'entrée/sortie (§6 de la
# spec) sans toucher au score composite (score_dynamique_recente reste
# sur la MM200, inchangé — hors périmètre, voir spec §2).
WEINSTEIN_MA_WEEKS = 30
WEINSTEIN_SLOPE_LOOKBACK_WEEKS = 4
WEINSTEIN_MIN_WEEKS = WEINSTEIN_MA_WEEKS + WEINSTEIN_SLOPE_LOOKBACK_WEEKS  # 34
WEINSTEIN_SLOPE_NOISE_FLOOR_PCT = 0.5  # % sur 4 semaines, sous ce seuil -> MM30s "plate"
WEINSTEIN_VOLUME_LOOKBACK_WEEKS = 30
WEINSTEIN_VOLUME_CONFIRMATION_MULTIPLE = 1.5


def classify_weinstein_stage(weekly_closes: pd.Series, weekly_volumes: pd.Series) -> dict:
    """Classe une société en phase Weinstein à partir de sa MM30 semaines
    et de sa pente (mesurée sur WEINSTEIN_SLOPE_LOOKBACK_WEEKS semaines) :

    - Phase 2 "Achat" : prix > MM30s ET pente montante.
    - Phase 4 "Déclin" : prix < MM30s ET pente descendante.
    - Tout le reste (MM30s plate, ou prix/pente en désaccord — une
      transition typique) : `stage_label="Neutre"`. `stage` reçoit
      quand même une valeur interne best-effort (1 si le prix est dans
      la moitié basse de son range 52 semaines, sinon 3) mais cette
      distinction n'est JAMAIS exposée comme label "Base"/"Distribution"
      tant qu'elle n'est pas fiable — voir spec §5.3.

    `stage=None, stage_label="Neutre"` si `weekly_closes` a moins de
    WEINSTEIN_MIN_WEEKS entrées (historique insuffisant) — jamais
    d'exception, même en cas de série vide.

    `volume_confirme` (informatif, n'affecte jamais `stage`) : True si
    le volume de la semaine courante dépasse WEINSTEIN_VOLUME_CONFIRMATION_MULTIPLE
    fois la moyenne des WEINSTEIN_VOLUME_LOOKBACK_WEEKS semaines
    PRÉCÉDENTES (la semaine courante est explicitement exclue de sa
    propre moyenne de référence, sinon un volume extrême gonflerait la
    moyenne à laquelle on le compare — point de correction identifié à
    la relecture de la spec, voir son §5.4)."""
    result = {"stage": None, "stage_label": "Neutre", "volume_confirme": False}
    if len(weekly_closes) < WEINSTEIN_MIN_WEEKS:
        return result

    ma30w = weekly_closes.rolling(WEINSTEIN_MA_WEEKS).mean()
    current_price = float(weekly_closes.iloc[-1])
    current_ma = float(ma30w.iloc[-1])
    prior_ma = float(ma30w.iloc[-1 - WEINSTEIN_SLOPE_LOOKBACK_WEEKS])
    if _is_missing(current_price) or _is_missing(current_ma) or _is_missing(prior_ma) or prior_ma == 0:
        return result

    slope_pct = (current_ma - prior_ma) / abs(prior_ma) * 100
    rising = slope_pct > WEINSTEIN_SLOPE_NOISE_FLOOR_PCT
    falling = slope_pct < -WEINSTEIN_SLOPE_NOISE_FLOOR_PCT
    above = current_price > current_ma
    below = current_price < current_ma

    if above and rising:
        result["stage"], result["stage_label"] = 2, "Achat"
    elif below and falling:
        result["stage"], result["stage_label"] = 4, "Déclin"
    else:
        window_52w = weekly_closes.tail(52)
        low_52w, high_52w = float(window_52w.min()), float(window_52w.max())
        midpoint = (low_52w + high_52w) / 2
        result["stage"] = 1 if current_price <= midpoint else 3
        # stage_label reste "Neutre" (défaut déjà posé ci-dessus)

    if len(weekly_volumes) >= WEINSTEIN_VOLUME_LOOKBACK_WEEKS + 1:
        recent_volume = weekly_volumes.iloc[-1]
        baseline_volume = weekly_volumes.iloc[-(WEINSTEIN_VOLUME_LOOKBACK_WEEKS + 1):-1].mean()
        if not _is_missing(recent_volume) and not _is_missing(baseline_volume) and baseline_volume > 0:
            result["volume_confirme"] = bool(recent_volume > baseline_volume * WEINSTEIN_VOLUME_CONFIRMATION_MULTIPLE)

    return result


def _weinstein_phase_transition(weekly_closes: pd.Series) -> bool:
    """True seulement la semaine ou le stage devient "Achat" (ne l'etait
    pas la semaine precedente). Appelle deux fois classify_weinstein_stage
    (semaine courante, puis l'historique prive de sa derniere semaine) et
    compare deux chaines stage_label -- jamais un tableau numpy/pandas de
    labels vectorise sur tout l'historique : voir la section "Deviations"
    du plan d'implementation pour pourquoi cette approche evite par
    construction le bug numpy/pandas object-dtype du backtest (il n'y a
    ici qu'une egalite de chaines scalaires, aucune negation de tableau
    object contenant des NaN). weekly_volumes n'influence jamais stage/
    stage_label (voir le docstring de classify_weinstein_stage) -- une
    Series vide suffit pour les deux appels."""
    empty_volumes = pd.Series(dtype=float)
    current = classify_weinstein_stage(weekly_closes, empty_volumes)
    previous = classify_weinstein_stage(weekly_closes.iloc[:-1], empty_volumes)
    return current["stage_label"] == "Achat" and previous["stage_label"] != "Achat"


RS_LOOKBACK_WEEKS = 13
RS_TOP_PERCENTILE = 0.70

# Revue finale de branche, constat I1 (donnees reelles) : price_history.json
# peut rester plusieurs semaines sans se rafraichir pour un ticker donne
# (marche non couvert ce run-ci, panne yfinance persistante...) sans que
# cela leve jamais d'exception plus haut dans le pipeline -- la cloture
# hebdomadaire la plus recente de ce ticker peut donc etre bien plus
# vieille que `today`. Sans garde, un tel ticker rebasculerait "Achat"
# avec un stage_label toujours fige sur ces vieux prix et re-emettrait
# un signal chaque jour, horodate `today` alors que rien de nouveau ne
# s'est produit. Au-dela de ce nombre de jours calendaires entre `today`
# et la derniere cloture hebdomadaire reellement observee, le ticker est
# exclu de l'emission de signal (voir la boucle finale ci-dessous).
WEINSTEIN_RS_STALE_PRICE_DAYS = 5


def _thirteen_week_return(weekly_closes: pd.Series) -> float | None:
    """Rendement sur les RS_LOOKBACK_WEEKS dernieres semaines de cloture
    hebdomadaire. None si l'historique est trop court ou si la valeur de
    base est absente/nulle -- jamais de division par zero ni d'exception."""
    if len(weekly_closes) < RS_LOOKBACK_WEEKS + 1:
        return None
    base = float(weekly_closes.iloc[-(RS_LOOKBACK_WEEKS + 1)])
    if _is_missing(base) or base == 0:
        return None
    current = float(weekly_closes.iloc[-1])
    if _is_missing(current):
        return None
    return current / base - 1


def _relative_strength_percentiles(returns_by_ticker: dict[str, float]) -> dict[str, float]:
    """Percentile cross-sectionnel (0.0-1.0) du rendement 13 semaines de
    chaque ticker PARMI les tickers fournis seulement -- l'appelant
    (compute_weinstein_rs_signal) ne doit passer que les tickers de
    target_markets, jamais l'univers complet (voir Decision validee n°2
    du spec)."""
    if not returns_by_ticker:
        return {}
    series = pd.Series(returns_by_ticker)
    return series.rank(pct=True).to_dict()


# Dupliquee depuis ibkr_bot.signals.INDICES_IN_SCOPE plutot qu'importee :
# importer ibkr_bot depuis indices_score creerait une dependance inverse
# site->bot (voir Decision validee n°2 du spec) -- a relire si une
# meilleure option apparait.
IBKR_WEINSTEIN_RS_MARKETS = ("CAC40", "DAX", "NASDAQ", "DOW", "FTSE", "SMI", "IBEX35", "FTSEMIB")

WEINSTEIN_RS_SIGNAL_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "docs", "ibkr_weinstein_rs_signal.json")


def compute_weinstein_rs_signal(
    companies: list[dict], price_history: list[dict],
    target_markets: tuple[str, ...] = IBKR_WEINSTEIN_RS_MARKETS,
    today: str | None = None, path: str = WEINSTEIN_RS_SIGNAL_PATH,
) -> dict:
    """Signal Weinstein+force relative pour ibkr_bot (spec
    2026-12-03-ibkr-bot-weinstein-rs-signal-design.md), entierement separe
    du signal fondamental public ("entree", compute_company_alerts) --
    n'ecrit jamais dans signal_tracking.json ni dans l'alerts[] d'un
    company. Signal = bascule de phase vers Achat CETTE semaine (voir
    _weinstein_phase_transition) ET percentile de force relative 13
    semaines >= RS_TOP_PERCENTILE, le percentile n'etant calcule que
    parmi les tickers de `target_markets` (jamais l'univers complet de
    `companies`/`price_history`, voir Decision validee n°2 du spec).
    Degrade toujours vers {"updated": today, "signals": []} ecrit tel
    quel si l'ecriture echoue -- ne doit jamais faire echouer main().

    Revue finale de branche : deux gardes supplementaires dans la boucle
    finale ci-dessous (constats I1 et I2, verifies sur donnees reelles) --
    (I1) un ticker dont la derniere cloture hebdomadaire connue remonte a
    plus de WEINSTEIN_RS_STALE_PRICE_DAYS jours calendaires avant `today`
    est exclu, pour ne jamais horodater `today` un signal fonde sur des
    prix perimes ; (I2) un ticker ayant deja declenche un signal pour une
    date tombant dans la MEME semaine ISO que `today` (lu dans le fichier
    `path` existant, AVANT qu'il ne soit reecrit plus bas) n'est pas
    re-emis -- une bascule de phase hebdomadaire calculee sur une semaine
    encore incomplete peut changer de valeur plusieurs jours de suite
    (voir _weinstein_phase_transition) sans qu'il s'agisse d'une
    nouvelle transition reelle.

    Correctif regression I2-bis (revue finale de branche) : un signal
    ainsi suppresse par (I2) est tout de meme reporte tel quel (meme
    `triggered_date` d'origine) dans le fichier reecrit plus bas, au lieu
    d'etre simplement perdu -- sinon, comme indices.yml execute ce calcul
    deux fois par jour avant le timer quotidien du bot, le 2e run du jour
    effacait silencieusement le signal emis par le 1er avant que le bot
    n'ait eu l'occasion de le lire, et plus aucune entree Weinstein+RS
    n'etait jamais vue en production. Le report est sans risque pour
    collect_weinstein_rs_signals (ibkr_bot/signals.py), qui ne retient un
    signal pour une entree que si `triggered_date == today` exactement --
    un signal reporte avec une date plus ancienne cette semaine ne
    declenche donc jamais une 2e entree."""
    today = today or datetime.today().strftime("%Y-%m-%d")
    today_ts = pd.Timestamp(today)
    current_iso_week = today_ts.isocalendar()[:2]

    try:
        with open(path, encoding="utf-8") as fh:
            _previous_payload = json.load(fh)
    except Exception:
        _previous_payload = {}
    if not isinstance(_previous_payload, dict):
        _previous_payload = {}
    already_fired_this_week: set[str] = set()
    carried_forward_signals: list[dict] = []
    for _prev_signal in _previous_payload.get("signals", []):
        _prev_ticker = _prev_signal.get("ticker")
        _prev_date = _prev_signal.get("triggered_date")
        if not _prev_ticker or not _prev_date:
            continue
        try:
            _prev_iso_week = pd.Timestamp(_prev_date).isocalendar()[:2]
        except Exception:
            continue
        if _prev_iso_week == current_iso_week:
            already_fired_this_week.add(_prev_ticker)
            carried_forward_signals.append(_prev_signal)

    scoped_index_by_ticker = {
        c["ticker"]: c["index"] for c in companies if c.get("index") in target_markets
    }

    entries_by_ticker: dict[str, list[dict]] = {}
    for entry in price_history:
        ticker = entry.get("ticker")
        if ticker in scoped_index_by_ticker:
            entries_by_ticker.setdefault(ticker, []).append(entry)

    weekly_closes_by_ticker: dict[str, pd.Series] = {}
    for ticker, entries in entries_by_ticker.items():
        df = pd.DataFrame(entries)
        df["date"] = pd.to_datetime(df["date"])
        series = df.set_index("date")["price"].sort_index()
        weekly = series.resample("W").last().dropna()
        if len(weekly) >= WEINSTEIN_MIN_WEEKS:
            weekly_closes_by_ticker[ticker] = weekly

    returns_by_ticker: dict[str, float] = {}
    for ticker, weekly in weekly_closes_by_ticker.items():
        ret = _thirteen_week_return(weekly)
        if ret is not None:
            returns_by_ticker[ticker] = ret
    percentiles = _relative_strength_percentiles(returns_by_ticker)

    current_price_by_ticker = {
        c["ticker"]: c.get("current_price") for c in companies if c.get("ticker")
    }

    signals = []
    for ticker, weekly in weekly_closes_by_ticker.items():
        if (today_ts - weekly.index[-1]).days > WEINSTEIN_RS_STALE_PRICE_DAYS:
            continue
        if ticker in already_fired_this_week:
            continue
        if not _weinstein_phase_transition(weekly):
            continue
        percentile = percentiles.get(ticker)
        if percentile is None or percentile < RS_TOP_PERCENTILE:
            continue
        current_price = current_price_by_ticker.get(ticker)
        if _is_missing(current_price):
            continue
        signals.append({
            "ticker": ticker,
            "index": scoped_index_by_ticker[ticker],
            "entry_price": current_price,
            "triggered_date": today,
            "rs_percentile": round(percentile, 4),
        })

    # (I2-bis) Un ticker suppresse ci-dessus par le garde-fou I2 (deja
    # declenche cette semaine ISO) ne doit pas pour autant disparaitre du
    # fichier reecrit plus bas -- sa `triggered_date` d'origine (plus
    # ancienne cette semaine) le rend inoffensif pour
    # collect_weinstein_rs_signals (qui ne filtre que
    # triggered_date == today), donc le reporter tel quel ne cause jamais
    # de double entree ; ne pas le reporter, en revanche, l'effacait du
    # fichier au prochain run (indices.yml tourne deux fois par jour avant
    # le timer du bot) et empechait le bot de jamais voir le signal.
    signals_by_ticker = {s["ticker"]: s for s in carried_forward_signals}
    signals_by_ticker.update({s["ticker"]: s for s in signals})
    payload = {"updated": today, "signals": list(signals_by_ticker.values())}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2, allow_nan=False)
    except Exception as e:
        print(f"Erreur ecriture du signal Weinstein+RS : {e}")
    return payload


def estimate_entry_exit_prices(
    fair_value: float | None, ma200: float | None,
    beta: float | None, ecart_pct_ma200: float | None,
    stage_label: str | None = None,
) -> dict:
    """Combine repère de valorisation (juste valeur ± marge pondérée par le
    bêta) et repère technique (MM200 décalée selon la dynamique récente) en
    moyennant ceux disponibles. Renvoie {"entry": float | None,
    "exit": float | None} — None des deux côtés si ni la valorisation ni la
    MM200 ne sont disponibles.

    `stage_label` (voir classify_weinstein_stage) : en phase "Déclin", le
    repère technique est exclu des candidats — proposer un point d'entrée
    fondé sur une MM200 alors que la MM30 semaines confirme un déclin
    n'a pas de sens, même si le titre paraît bon marché par la
    valorisation seule. `None` (défaut, comportement d'avant ce
    correctif) ou toute autre valeur ("Achat", "Neutre") ne change rien
    au calcul existant."""
    valuation_margin = _risk_adjusted_margin(
        beta, VALUATION_MARGIN_BASE, VALUATION_MARGIN_MIN, VALUATION_MARGIN_MAX
    )
    technical_margin = _risk_adjusted_margin(
        beta, TECHNICAL_MARGIN_BASE, TECHNICAL_MARGIN_MIN, TECHNICAL_MARGIN_MAX
    )
    momentum_adjustment = _momentum_adjustment(ecart_pct_ma200)

    entry_candidates = []
    exit_candidates = []
    if fair_value is not None:
        entry_candidates.append(fair_value * (1 - valuation_margin))
        exit_candidates.append(fair_value * (1 + valuation_margin))
    if ma200 is not None and not _is_missing(ma200) and stage_label != "Déclin":
        entry_candidates.append(ma200 * (1 + momentum_adjustment))
        exit_candidates.append(ma200 * (1 + technical_margin + momentum_adjustment))
    entry = sum(entry_candidates) / len(entry_candidates) if entry_candidates else None
    exit_price = sum(exit_candidates) / len(exit_candidates) if exit_candidates else None
    return {"entry": entry, "exit": exit_price}


FRED_RISK_FREE_SERIES = "IRLTLT01FRM156N"  # OAT 10 ans (France), FRED/OCDE, mensuel
FRED_RISK_FREE_SERIES_US = "DGS10"  # Treasury 10 ans (US), FRED, quotidien — ajouté avec le Nasdaq-100 : le taux sans risque du CAPM doit correspondre à la devise des cash-flows valorisés (dollars pour le Nasdaq), pas être le taux France appliqué partout par défaut.
FRED_RISK_FREE_SERIES_UK = "IRLTLT01GBM156N"  # Gilt 10 ans (UK), FRED/OCDE, mensuel — même série/fréquence que la France, ajouté avec le FTSE 100.
FRED_RISK_FREE_SERIES_CH = "IRLTLT01CHM156N"  # Emprunt confédéral 10 ans (Suisse), FRED/OCDE, mensuel — même famille de série que France/UK, ajouté avec le SMI.
FRED_RISK_FREE_SERIES_JP = "IRLTLT01JPM156N"  # JGB 10 ans (Japon), FRED/OCDE, mensuel — même famille de série que France/UK/Suisse, ajouté avec le Nikkei 225.
FRED_RISK_FREE_SERIES_CA = "IRLTLT01CAM156N"  # Obligation d'État 10 ans (Canada), FRED/OCDE, mensuel — même famille de série, ajouté avec le TSX 60. Vérifié directement via l'API FRED (dernière valeur réelle ~3,88% en 09/2026).
FRED_RISK_FREE_SERIES_AU = "IRLTLT01AUM156N"  # Obligation d'État 10 ans (Australie), FRED/OCDE, mensuel — même famille de série, ajouté avec l'ASX 200. Vérifié directement via l'API FRED (dernière valeur réelle ~5,28% en 09/2026).

# Taux sans risque à utiliser selon la devise de l'entreprise (voir
# INDEX_CURRENCY) — CAC40/DAX (EUR) gardent le taux France historique,
# NASDAQ/DOW (USD) utilisent le Treasury US, FTSE (GBP) utilise le gilt
# UK. Rempli dans main() une fois les taux récupérés (un seul appel FRED
# par série et par run, pas par entreprise).
#
# HKD -> Treasury US (DGS10), pas le proxy générique COST_OF_CAPITAL_PROXY
# (audit I7, volet 4) : aucune série FRED de taux long terme n'existe pour
# le HKD (Hong Kong hors OCDE, voir le commentaire au-dessus de
# HANGSENG_COMPANIES) -- ce fait ne change pas -- mais le peg HKD/USD
# (currency board depuis 1983, ~7.8 HKD/USD) rend le Treasury US bien plus
# pertinent comme proxy que le repli générique déconnecté de tout marché
# réel, qui s'appliquait jusqu'ici à toutes les sociétés HKD.
RISK_FREE_SERIES_BY_CURRENCY = {
    "EUR": FRED_RISK_FREE_SERIES,
    "USD": FRED_RISK_FREE_SERIES_US,
    "GBP": FRED_RISK_FREE_SERIES_UK,
    "CHF": FRED_RISK_FREE_SERIES_CH,
    "JPY": FRED_RISK_FREE_SERIES_JP,
    "HKD": FRED_RISK_FREE_SERIES_US,
    "CAD": FRED_RISK_FREE_SERIES_CA,
    "AUD": FRED_RISK_FREE_SERIES_AU,
}

RISK_FREE_RATE_CACHE_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "docs", "risk_free_rate_cache.json"
)


def load_risk_free_rate_cache(path: str = RISK_FREE_RATE_CACHE_PATH) -> dict:
    """{devise: taux} du dernier run où fetch_risk_free_rate a réussi pour
    cette devise. {} si le fichier est absent ou corrompu, jamais
    d'exception -- même contrat que load_dividend_history. Sert de repli
    quand une panne FRED transitoire renvoie None (audit 2026-10-02,
    critique n°2) : le dernier taux réellement observé est une bien
    meilleure estimation que COST_OF_CAPITAL_PROXY (8%, une constante
    générique sans rapport avec le marché réel ce jour-là)."""
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def save_risk_free_rate_cache(rates: dict, path: str = RISK_FREE_RATE_CACHE_PATH) -> None:
    """Persiste `rates` (devise -> taux) tel quel -- c'est à l'appelant de
    ne passer que les devises réellement récupérées ce run (jamais un
    repli ne doit écraser un taux précédemment observé avec succès).
    Dégrade silencieusement sur erreur d'écriture, ne doit jamais faire
    échouer main() (même contrat que update_dividend_history)."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(rates, fh, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except Exception as e:
        print(f"Erreur cache taux sans risque : {e}")


def fetch_risk_free_rate(series_id: str = FRED_RISK_FREE_SERIES) -> float | None:
    """Dernier taux publié pour la série FRED donnée (par défaut, OAT 10
    ans France, IRLTLT01FRM156N, mensuelle avec ~1-2 mois de décalage) —
    taux sans risque pour le CAPM. Passer FRED_RISK_FREE_SERIES_US pour le
    Treasury 10 ans US (quotidien). None si la clé API FRED est absente
    (aucun appel réseau dans ce cas) ou en cas d'échec réseau/API : les
    entreprises concernées retombent alors sur COST_OF_CAPITAL_PROXY pour
    ce run."""
    api_key = os.environ.get("FRED_API_KEY")
    if not api_key:
        return None
    try:
        start = (datetime.today() - timedelta(days=120)).strftime("%Y-%m-%d")
        resp = requests.get(
            "https://api.stlouisfed.org/fred/series/observations",
            params={
                "series_id": series_id,
                "api_key": api_key,
                "file_type": "json",
                "observation_start": start,
            },
            timeout=15,
        )
        resp.raise_for_status()
        obs = [o for o in resp.json()["observations"] if o["value"] != "."]
        if not obs:
            return None
        return float(obs[-1]["value"])
    except Exception:
        return None


# Ticker Yahoo Finance + sens de cotation pour convertir une devise vers
# USD — vérifié empiriquement (query1.finance.yahoo.com/v8/finance/chart) :
# EUR/GBP/CHF cotent XXXUSD=X en direct (USD par unité de devise, ex.
# EURUSD=X≈1.15 -> multiplier) ; JPY/HKD cotent XXX=X en indirect (unités
# de devise par USD, ex. JPY=X≈157 -> diviser). Confirmé croisé : JPY=X et
# USDJPY=X renvoient la même valeur, CHFUSD=X et USDCHF=X sont réciproques
# l'un de l'autre. USD n'a pas d'entrée : identité, voir fetch_fx_rate_to_usd.
FX_TICKER_TO_USD = {
    "EUR": ("EURUSD=X", "multiply"),
    "GBP": ("GBPUSD=X", "multiply"),
    "CHF": ("CHFUSD=X", "multiply"),
    "JPY": ("JPY=X", "divide"),
    "HKD": ("HKD=X", "divide"),
    "CNY": ("CNY=X", "divide"),  # cotation indirecte comme JPY/HKD (constat C1 — Hang Seng reportant en CNY)
    # Ajoutés 2026-11-14 (TSX 60 / ASX 200) : direction vérifiée en direct
    # via yfinance avant d'écrire ces deux lignes (CAD=X ~1,43 = cotation
    # indirecte USD/CAD comme JPY/HKD/CNY ; AUDUSD=X ~0,68 = cotation
    # directe comme EUR/GBP/CHF) — jamais supposée depuis le nom du
    # ticker seul.
    "CAD": ("CAD=X", "divide"),
    "AUD": ("AUDUSD=X", "multiply"),
    # Ajoutés 2026-10-09 (consolidation) : absence de ces deux devises
    # dans la table faisait échouer fetch_fx_rate pour BGEO.L (comptes en
    # GEL, cotation GBp/GBP) et INPST.AS (comptes en PLN, cotation EUR),
    # dégradant currency_mismatch_unresolved=True et donc
    # shares_outstanding forcé à 0.0 (P/E, P/B, fair_value à zéro) alors
    # que les comptes et le prix sont tous les deux disponibles — vérifié
    # en direct via yfinance (GEL=X ~2.59, PLN=X ~3.9, même convention
    # indirecte que JPY/HKD/CNY).
    "GEL": ("GEL=X", "divide"),
    "PLN": ("PLN=X", "divide"),
}


def fetch_fx_rate_to_usd(currency: str) -> float | None:
    """Taux de change vers USD pour convertir une capitalisation boursière
    en devise locale avant de la comparer aux seuils de _size_premium
    (SIZE_PREMIUM_BANDS, en USD par convention) — voir estimate_cost_of_equity.
    USD -> 1.0 sans appel réseau. None si la devise n'est pas gérée, si
    yfinance n'est pas installé, ou si l'appel échoue (repli sur
    COST_OF_CAPITAL_PROXY chez l'appelant final, même contrat que
    fetch_risk_free_rate) — ne lève jamais d'exception."""
    if currency == "USD":
        return 1.0
    mapping = FX_TICKER_TO_USD.get(currency)
    if mapping is None or yf is None:
        return None
    ticker, direction = mapping
    try:
        history = yf.Ticker(ticker).history(period="5d")["Close"]
        rate = float(history.iloc[-1]) if len(history) else None
        if rate is None or _is_missing(rate) or rate <= 0:
            return None
        return rate if direction == "multiply" else 1 / rate
    except Exception:
        return None


def fetch_fx_rate(from_currency: str, to_currency: str) -> float | None:
    """Taux de change pour convertir un montant de `from_currency` vers
    `to_currency`, composé à partir de fetch_fx_rate_to_usd (pivot USD —
    toutes les devises gérées sont cotées contre USD, pratique de marché
    standard). None si l'une des deux devises n'est pas gérée ou si
    l'appel réseau échoue — jamais d'exception (fetch_fx_rate_to_usd ne
    lève déjà jamais)."""
    if from_currency == to_currency:
        return 1.0
    rate_from_usd = fetch_fx_rate_to_usd(from_currency)
    rate_to_usd = fetch_fx_rate_to_usd(to_currency)
    if rate_from_usd is None or rate_to_usd is None:
        return None
    return rate_from_usd / rate_to_usd


MARKET_RISK_PREMIUM = 5.0        # % prime de risque marché (hypothèse fixe)

SIZE_PREMIUM_BANDS = [
    (50_000_000_000, 0.0),
    (10_000_000_000, 0.5),
    (2_000_000_000, 1.5),
    (0, 3.0),
]


def _size_premium(market_cap: float) -> float:
    """Prime de taille (points ajoutés au coût des fonds propres) selon
    la capitalisation boursière — parcourt les bandes de la plus grande à
    la plus petite, renvoie la première dont le seuil est strictement
    dépassé."""
    for threshold, premium in SIZE_PREMIUM_BANDS:
        if market_cap > threshold:
            return premium
    return SIZE_PREMIUM_BANDS[-1][1]


DEBT_WEIGHT_CAP = 0.75  # part maximale de la dette dans la pondération du WACC
                         # (voir estimate_wacc) — sans ce plafond, un constructeur
                         # auto dont la dette de financement captif (crédit aux
                         # clients/concessionnaires via sa filiale financière,
                         # sans rapport avec le risque de l'activité industrielle)
                         # écrase largement une capitalisation boursière déprimée
                         # fait retomber le WACC quasiment au seul coût de la
                         # dette — repéré sur Volkswagen (WACC à 3.4%, en dessous
                         # du coût de la dette après impôt à taux constant, alors
                         # qu'un WACC industriel plausible est plutôt 6-9%).


def estimate_cost_of_equity(
    risk_free_rate: float | None, beta: float | None, market_cap: float | None,
    fx_rate_to_usd: float | None,
) -> float | None:
    """Coût des seuls fonds propres (CAPM + prime de taille, Vernimmen) —
    sans mélange avec le coût de la dette, contrairement au WACC
    (estimate_wacc, qui appelle cette fonction en interne). Exposée
    séparément pour estimate_asset_based_price : le ROE d'une entreprise
    se compare au coût de SES fonds propres, pas au WACC — une dette bon
    marché (ex : financement captif d'un constructeur auto) fait
    baisser le WACC sans rendre les fonds propres eux-mêmes moins
    exigeants. None si une donnée nécessaire manque/est invalide. Ne
    lève jamais d'exception.

    `market_cap` est attendu dans la devise locale de l'entreprise ;
    `fx_rate_to_usd` (voir fetch_fx_rate_to_usd) le convertit en USD
    juste avant _size_premium (dont les seuils sont en USD par
    convention) — sans cette conversion, une capitalisation en yens ou
    en dollars de Hong Kong se comparait directement aux mêmes seuils
    qu'une capitalisation en euros ou en dollars US, ce qui faisait
    passer la quasi-totalité de la cote japonaise/hongkongaise pour des
    méga-capitalisations (prime de taille nulle)."""
    if (
        risk_free_rate is None or _is_missing(risk_free_rate)
        or beta is None or _is_missing(beta)
        or market_cap is None or _is_missing(market_cap) or market_cap <= 0
        or fx_rate_to_usd is None or _is_missing(fx_rate_to_usd) or fx_rate_to_usd <= 0
    ):
        return None
    try:
        market_cap_usd = market_cap * fx_rate_to_usd
        return risk_free_rate + beta * MARKET_RISK_PREMIUM + _size_premium(market_cap_usd)
    except (TypeError, ValueError):
        return None


def estimate_wacc(
    risk_free_rate: float | None,
    beta: float | None,
    market_cap: float | None,
    total_debt: float | None,
    tax_rate: float | None,
    fx_rate_to_usd: float | None,
    implied_cost_of_debt: float | None = None,
) -> float | None:
    """WACC par entreprise (CAPM + prime de taille, Vernimmen). None si une
    donnée nécessaire manque/est invalide — le repli sur
    COST_OF_CAPITAL_PROXY se fait chez l'appelant, pas ici. Ne lève jamais
    d'exception, même si une donnée yfinance est d'un type inattendu
    (ex : bêta remonté comme chaîne de caractères).

    La pondération dette/fonds propres est plafonnée à DEBT_WEIGHT_CAP
    (voir sa docstring) plutôt que d'utiliser directement le ratio de
    marché total_debt/(market_cap+total_debt), pour ne pas laisser une
    dette de financement captif (constructeurs auto notamment) écraser
    le coût des fonds propres dans le mix.

    `implied_cost_of_debt` (optionnel, audit I7 volet 1 — voir
    _compute_implied_cost_of_debt) : coût de la dette PRE-tax propre à
    l'entreprise (|Interest Expense|/Total Debt, borné), utilisé à la
    place de DEBT_INTEREST_RATE_PROXY (taux unique de 3% pour toutes les
    sociétés) quand fourni. Défaut None, rétrocompatible (repli sur
    DEBT_INTEREST_RATE_PROXY comme avant).

    `fx_rate_to_usd` n'est transmis qu'à estimate_cost_of_equity (pour la
    prime de taille) — `market_cap` reste en devise locale pour le ratio
    dette/capital ci-dessous, puisque `total_debt` est dans la même
    devise locale : convertir l'un sans l'autre fausserait ce ratio."""
    cost_of_equity = estimate_cost_of_equity(risk_free_rate, beta, market_cap, fx_rate_to_usd)
    if (
        cost_of_equity is None
        or total_debt is None or _is_missing(total_debt) or total_debt < 0
        or tax_rate is None or _is_missing(tax_rate)
    ):
        return None
    try:
        cost_of_debt_pretax = (
            implied_cost_of_debt if implied_cost_of_debt is not None else DEBT_INTEREST_RATE_PROXY
        )
        cost_of_debt_after_tax = cost_of_debt_pretax * (1 - tax_rate)
        total_capital = market_cap + total_debt
        debt_weight = min(total_debt / total_capital, DEBT_WEIGHT_CAP)
        equity_weight = 1 - debt_weight
        return equity_weight * cost_of_equity + debt_weight * cost_of_debt_after_tax
    except (TypeError, ValueError, ZeroDivisionError):
        return None


FAIR_VALUE_SANITY_FLOOR = 0.15    # fair_value ne descend jamais sous 15% du cours actuel
FAIR_VALUE_SANITY_CEILING = 6.0   # ni au-dessus de 6x le cours actuel (audit I7) — calibré
                                   # sur la distribution réelle observée (p1≈0.12x, p99≈5.0x
                                   # sur les 695 sociétés valorisées, 2026-09-24) ; sans cette
                                   # borne, une valeur terminale de Gordon dégénérée (WACC à
                                   # peine au-dessus de DCF_MIN_DISCOUNT_SPREAD) ou une
                                   # moyenne EV/EBITDA 5 ans faussée par un exercice aberrant
                                   # pouvait produire une juste valeur absurde (cas réels :
                                   # Rakuten 4755.T à 46x le cours, Fincantieri FCT.MI à 11x).


def estimate_valuation_targets(
    data: dict, cost_of_capital: float, cost_of_equity: float | None = None,
    risk_free_rate: float | None = None,
) -> dict:
    """Combine DCF, actif net et multiples en une juste valeur (pondérée
    par le profil sectoriel — voir VALUATION_METHOD_WEIGHTS), puis en
    repères d'entrée/sortie. Toujours ces 3 clés en sortie, valeurs à None
    si non calculables (jamais d'exception). `cost_of_capital` est le taux
    d'actualisation du DCF (WACC de l'entreprise, ou COST_OF_CAPITAL_PROXY
    en repli — résolu par l'appelant). `cost_of_equity` (optionnel) sert
    de référence à la décote qualité de la valeur comptable
    (estimate_asset_based_price) au lieu du WACC — repli sur
    `cost_of_capital` si absent, pour ne rien changer au comportement des
    appelants existants qui ne le fournissent pas. `risk_free_rate`
    (optionnel, audit I7 volet 2) : transmis tel quel à estimate_dcf_price
    pour plafonner la croissance terminale du DCF au taux sans risque de
    la devise de l'entreprise — voir sa docstring.

    La juste valeur combinée est bornée entre FAIR_VALUE_SANITY_FLOOR et
    FAIR_VALUE_SANITY_CEILING fois `current_price` (audit I7) — filet de
    sécurité final, appliqué quelle que soit la méthode à l'origine d'un
    résultat dégénéré, plutôt que de traquer chaque cause possible
    individuellement. Aucune borne appliquée si `current_price` est
    indisponible (rien à quoi comparer)."""
    sector_profile = sector_risk_profile(data["sector"])
    # Point de départ du DCF lissé sur 2 exercices pour les cycliques (voir
    # extract_ratios/fcf_normalized) plutôt que le seul dernier exercice,
    # qui peut être en haut ou en bas de cycle pour ce type d'entreprise.
    dcf_fcf = data["fcf_normalized"] if sector_profile == "cyclique" else data["fcf"]
    dcf_price = estimate_dcf_price(
        dcf_fcf, data["cagr_ebitda"], data["net_debt"], data["shares_outstanding"],
        cost_of_capital, risk_free_rate,
    )
    asset_price = estimate_asset_based_price(
        data["equity"], data["shares_outstanding"], data["roe"],
        cost_of_equity if cost_of_equity is not None else cost_of_capital,
        allow_premium=bool(data.get("is_financial") or data.get("is_trust")),
    )
    multiple_price = (
        estimate_multiple_based_price(
            data["current_price"], data["current_ev_ebitda"], data["avg_ev_ebitda_5y"]
        )
        if data["current_price"] is not None else None
    )
    fair_value = estimate_fair_value(dcf_price, asset_price, multiple_price, sector_profile)
    if fair_value is not None and data["current_price"]:
        fair_value = _clamp(
            fair_value,
            data["current_price"] * FAIR_VALUE_SANITY_FLOOR,
            data["current_price"] * FAIR_VALUE_SANITY_CEILING,
        )
    entry_exit = estimate_entry_exit_prices(
        fair_value, data["ma200"], data["beta"], data["ecart_pct_ma200"],
        stage_label=data.get("stage_label"),
    )
    return {
        "fair_value": fair_value,
        "entry_price": entry_exit["entry"],
        "exit_price": entry_exit["exit"],
    }


def load_previous_company_analyses() -> dict:
    """Lit le docs/indices.json du run précédent (déjà commité) pour en
    extraire, par ticker, l'analyse financière et la date de trimestre
    qu'elle couvre, ainsi que la classification (résumé/sentiment/
    importance) déjà attribuée à chaque actu par son lien
    (`news_classifications`) — voir fetch_news, qui la réutilise au lieu
    de rappeler Claude sur une actu déjà vue, pour que la classification
    d'un article donné reste stable d'un run à l'autre plutôt que de
    dériver (ex : "majeure" un jour, "mineure" le lendemain pour le même
    article) et faire disparaître/réapparaître l'alerte "actu_majeure" au
    hasard. {} si le fichier n'existe pas encore ou est illisible —
    jamais d'exception."""
    if not os.path.exists(OUTPUT_JSON_PATH):
        return {}
    try:
        with open(OUTPUT_JSON_PATH, encoding="utf-8") as fh:
            previous = json.load(fh)
        return {
            c["ticker"]: {
                "financial_analysis_html": c.get("financial_analysis_html"),
                "financial_analysis_quarter": c.get("financial_analysis_quarter"),
                "news_classifications": {
                    n["link"]: {
                        "summary": n.get("summary"),
                        "sentiment": n.get("sentiment"),
                        "importance": n.get("importance"),
                    }
                    for n in c.get("news", [])
                    if n.get("link")
                },
            }
            for c in previous.get("companies", [])
            if c.get("ticker")
        }
    except Exception:
        return {}


def load_previous_alert_kinds() -> dict:
    """Lit le docs/indices.json du run précédent pour en extraire, par
    ticker, l'ensemble des types d'alerte actifs hier (ex : {"entree"}) —
    permet de détecter un signal "entrée" nouvellement apparu aujourd'hui
    plutôt qu'un signal qui persiste depuis plusieurs jours (pas de mail
    à répétition tant que le cours reste proche du repère). {} si le
    fichier n'existe pas encore ou est illisible — jamais d'exception."""
    if not os.path.exists(OUTPUT_JSON_PATH):
        return {}
    try:
        with open(OUTPUT_JSON_PATH, encoding="utf-8") as fh:
            previous = json.load(fh)
        return {
            c["ticker"]: {a["kind"] for a in c.get("alerts", [])}
            for c in previous.get("companies", [])
            if c.get("ticker")
        }
    except Exception:
        return {}


def load_previous_alerted_news_links() -> dict:
    """Lit le docs/indices.json du run précédent pour en extraire, par
    ticker, les liens d'actus déjà signalées par une alerte "actu_majeure"
    — permet de ne jamais re-notifier deux fois pour la même actu tant
    qu'elle reste dans la fenêtre de NEWS_SENTIMENT_WINDOW_DAYS. {} si le
    fichier n'existe pas encore ou est illisible — jamais d'exception."""
    if not os.path.exists(OUTPUT_JSON_PATH):
        return {}
    try:
        with open(OUTPUT_JSON_PATH, encoding="utf-8") as fh:
            previous = json.load(fh)
        return {
            c["ticker"]: {
                a["link"] for a in c.get("alerts", [])
                if a.get("kind") == "actu_majeure" and a.get("link")
            }
            for c in previous.get("companies", [])
            if c.get("ticker")
        }
    except Exception:
        return {}


def compute_graham_defensive_badge(ratios: dict, is_financial: bool, is_trust: bool) -> dict:
    """Combine les critères Graham applicables au profil de la société en
    un badge "Investisseur défensif" — test strict (tous les critères
    présents doivent être vrais), pas un score compté sur N (voir spec
    §6.8). Une donnée manquante dans `ratios` (dict incomplet) dégrade
    chaque critère concerné vers False plutôt que de lever une exception
    ou de compter comme une réussite."""
    # bool(...) sur chaque critère assigné : `ratios` contient des
    # numpy.float64 (issus d'indexation pandas Series dans extract_ratios/
    # extract_ratios_financial), et une comparaison Python/numpy.float64
    # produit un numpy.bool_ — PAS une sous-classe du bool Python. Un
    # numpy.bool_ dans le payload final fait échouer json.dump(...,
    # allow_nan=False) dans main() avec TypeError: Object of type bool_ is
    # not JSON serializable, cassant l'export docs/indices.json sur tout
    # run réel (trouvé en revue finale de branche, jamais capturé par les
    # tests unitaires qui construisent `ratios` à la main avec des float
    # Python natifs).
    criteria = {}
    if not (is_financial or is_trust):
        criteria["structure_financiere"] = bool(
            ratios.get("current_ratio", 0.0) >= GRAHAM_CURRENT_RATIO_MIN
        )
    criteria["stabilite_benefices"] = bool(ratios.get("no_loss_years", False))
    criteria["dividendes"] = bool(
        ratios.get("dividend_streak_years", 0) >= GRAHAM_DIVIDEND_STREAK_MIN_YEARS
    )
    criteria["croissance_benefices"] = bool(
        ratios.get("cagr_net_income", 0.0) >= GRAHAM_EARNINGS_GROWTH_CAGR_MIN_PCT
    )
    current_pe = ratios.get("current_pe", 0.0)
    criteria["valorisation_pe"] = bool(0 < current_pe <= GRAHAM_PE_MAX)
    current_pb = ratios.get("current_pb", 0.0)
    graham_number = current_pe * current_pb if current_pb > 0 else None
    criteria["valorisation_graham_number"] = bool(
        graham_number is not None and 0 < graham_number <= GRAHAM_NUMBER_MAX
    )
    return {"eligible": bool(all(criteria.values())), "criteria": criteria}


CHAMPS_PRIX_ENTREE = ("current_price", "fair_value", "entry_price", "exit_price")


def convertit_prix_entree(entry: dict, devise_cotation, devise_indice: str, taux) -> dict:
    """Ramène les prix d'une entrée dans la devise de son indice. Une
    entreprise cotée dans une autre devise (CRH et Flutter en USD dans
    l'Euro Stoxx 50) affiche sinon un cours USD sous un symbole EUR. Si
    le taux est indisponible, les prix passent à None plutôt que d'être
    publiés dans la mauvaise devise (`prix_non_convertis` le signale)."""
    entry["devise_prix"] = devise_indice
    if not devise_cotation or devise_cotation == devise_indice:
        return entry
    if taux is None or _is_missing(taux) or taux <= 0:
        for champ in CHAMPS_PRIX_ENTREE:
            entry[champ] = None
        entry["prix_non_convertis"] = True
        return entry
    for champ in CHAMPS_PRIX_ENTREE:
        if not _is_missing(entry.get(champ)):
            entry[champ] = entry[champ] * taux
    return entry


def build_ratios_summary(data: dict, cost_of_capital: float) -> str:
    """Résumé textuel des ratios déjà calculés, injecté dans le prompt
    de generate_financial_analysis (« ne pas les recalculer, les
    interpréter »). Extrait tel quel de build_company_entry (audit
    2026-10-30) pour être réutilisable par le mode --generate-one sans
    dupliquer la logique."""
    if data["is_financial"]:
        # Profil financier (voir FINANCIAL_SECTOR_TICKERS) : ROE/ratio
        # de levier/CAGR résultat net plutôt que ROCE/dette nette-
        # EBITDA/ICR/CAGR EBITDA, absents pour ces entreprises.
        return (
            f"[Profil financier — méthodologie adaptée, EBITDA/EBIT non "
            f"disponibles pour cette entreprise] "
            f"ROE {data['roe']:.1f}%, capitaux propres/actif total "
            f"{data['leverage_ratio']:.1f}%, CAGR CA {data['cagr_ca']:+.1f}%/an, "
            f"CAGR résultat net {data['cagr_net_income']:+.1f}%/an, "
            f"conversion cash (OCF/résultat net) {data['cash_conversion']:.0f}%, "
            f"coût du capital {cost_of_capital:.1f}%"
        )
    if data["is_trust"]:
        # Profil trust d'investissement (voir TRUST_TICKERS) : décote/
        # prime sur NAV (proxy P/B) plutôt que ROCE/dette nette-EBITDA,
        # pas de notion de conversion de cash d'exploitation.
        pb_text = f"{data['current_pb']:.2f}x" if data["current_pb"] else "indisponible"
        return (
            f"[Profil trust d'investissement — méthodologie adaptée, "
            f"EBITDA/EBIT non disponibles, pas de cycle d'exploitation "
            f"classique] ROE {data['roe']:.1f}%, capitaux propres/actif "
            f"total {data['leverage_ratio']:.1f}%, CAGR CA "
            f"{data['cagr_ca']:+.1f}%/an, CAGR résultat net "
            f"{data['cagr_net_income']:+.1f}%/an, P/B (proxy décote/prime "
            f"sur NAV) {pb_text}, coût du capital {cost_of_capital:.1f}%"
        )
    # "indisponible" plutôt que le chiffre de repli (audit 2026-09-13,
    # même motif que les FactorResult ci-dessous) : sans ça, Claude
    # recevrait un faux "ROCE 0.0%"/"ICR 10.0x" et pourrait écrire une
    # analyse contredisant le facteur affiché juste à côté (qui dit
    # maintenant explicitement "Donnée indisponible").
    roce_text = f"{data['roce']:.1f}%" if data["roce_available"] else "indisponible"
    structure_available = data["structure_available"]
    net_debt_ebitda_text = f"{data['net_debt_ebitda']:.1f}x" if structure_available else "indisponible"
    icr_text = f"{data['icr']:.1f}x" if structure_available else "indisponible"
    fcf_conversion_text = f"{data['fcf_conversion']:.0f}%" if data["fcf_conversion_available"] else "indisponible"
    return (
        f"ROCE {roce_text}, ROE {data['roe']:.1f}%, "
        f"dette nette/EBITDA {net_debt_ebitda_text}, "
        f"ICR {icr_text}, CAGR CA {data['cagr_ca']:+.1f}%/an, "
        f"CAGR EBITDA {data['cagr_ebitda']:+.1f}%/an, "
        f"conversion FCF/EBITDA {fcf_conversion_text}, "
        f"coût du capital {cost_of_capital:.1f}%"
    )


def build_company_entry(
    ticker: str, name: str, risk_free_rate: float | None, previous_analyses: dict,
    index_key: str = "CAC40", also_indices: list[str] | None = None,
    fx_rate_to_usd: float | None = 1.0,
) -> dict:
    # `fx_rate_to_usd` par défaut à 1.0 (identité) plutôt que requis sans
    # défaut : la plupart des appelants/tests de cette fonction ne portent
    # pas sur le WACC/la conversion de devise — main() passe la vraie
    # valeur calculée par devise (voir fetch_fx_rate_to_usd), tout appelant
    # qui ne la fournit pas garde le comportement d'avant ce correctif.
    data = fetch_company_financials(ticker)
    sector = data["sector"]

    market_cap = (
        data["current_price"] * data["shares_outstanding"]
        if data["current_price"] is not None else None
    )
    wacc = estimate_wacc(
        risk_free_rate, data["beta"], market_cap, data["total_debt"], data["tax_rate"], fx_rate_to_usd,
        data.get("implied_cost_of_debt"),
    )
    cost_of_capital = wacc if wacc is not None else COST_OF_CAPITAL_PROXY
    cost_of_equity = estimate_cost_of_equity(risk_free_rate, data["beta"], market_cap, fx_rate_to_usd)

    previous = previous_analyses.get(ticker, {})
    current_quarter = data["latest_quarter_date"]
    # generate_financial_analysis n'est plus jamais appelée ici (audit
    # 2026-10-30, voir docs/superpowers/specs/2026-10-30-financial-analysis-on-demand-design.md) :
    # financial_analysis_html n'alimente ni le score (les factors
    # ci-dessous sont calculés indépendamment) ni les réponses de
    # l'assistant IA (déjà exclu de fiche_entreprise/comparer_entreprises
    # côté assistant_ia/tools.py) -- son seul lecteur réel est l'affichage
    # humain de la fiche détaillée du site. On garde donc simplement
    # l'ancien texte tel quel (potentiellement périmé par rapport à
    # current_quarter) ; seule la route à la demande (indices_score.py
    # --generate-one, voir le mode CLI plus bas) le régénère, pour le
    # ticker précis qu'un visiteur consulte.
    financial_analysis_html = previous.get("financial_analysis_html")
    financial_analysis_quarter = previous.get("financial_analysis_quarter")

    # Les news sont récupérées avant la construction des facteurs : le
    # facteur "Actualité récente" dépend du sentiment attaché à chaque
    # actu par fetch_news. Un échec total du flux RSS dégrade vers
    # news = [] (voir fetch_news / summarize_news_item, qui ne lèvent
    # jamais), ce qui fait à son tour retomber score_actualite_recente([])
    # sur son cas neutre — la dépendance se dégrade proprement de bout
    # en bout, sans faire perdre le score fondamental déjà calculable.
    try:
        news = fetch_news(name, previous.get("news_classifications", {}))
    except Exception as e:
        print(f"Erreur récupération news pour {name} : {e}")
        news = []

    # ROE (rendement pour les seuls actionnaires) benchmarké au coût des
    # capitaux propres, pas au WACC -- repli sur cost_of_capital seulement
    # si le Ke n'a pas pu être calculé (audit I4, voir score_rentabilite_financiere).
    cost_of_equity_for_roe = cost_of_equity if cost_of_equity is not None else cost_of_capital

    if data["is_financial"]:
        factors = [
            score_rentabilite_financiere(data["roe"], cost_of_equity_for_roe),
            score_structure_financiere_bancaire(data["leverage_ratio"]),
            score_croissance_financiere(data["cagr_ca"], data["cagr_net_income"]),
            score_generation_cash_financiere(data["cash_conversion"]),
            score_valorisation_financiere(
                data["current_pe"], data["avg_pe_5y"],
                data["current_pb"], data["avg_pb_5y"], data["cagr_net_income"],
            ),
            score_dynamique_recente(
                data["ecart_pct_ma200"], data["quarterly_yoy_growth_ca"], data["cagr_ca"],
            ),
            score_actualite_recente(news),
        ]
    elif data["is_trust"]:
        factors = [
            score_rentabilite_financiere(data["roe"], cost_of_equity_for_roe),
            score_structure_financiere_trust(data["net_debt"], data["equity"]),
            score_croissance_financiere(data["cagr_ca"], data["cagr_net_income"]),
            score_generation_cash_trust(),
            score_valorisation_trust(data["current_pb"]),
            score_dynamique_recente(
                data["ecart_pct_ma200"], data["quarterly_yoy_growth_ca"], data["cagr_ca"],
            ),
            score_actualite_recente(news),
        ]
    else:
        factors = [
            score_rentabilite(
                data["roce"], data["roe"], cost_of_capital,
                data_available=data["roce_available"],
            ),
            score_structure_financiere(
                data["net_debt_ebitda"], data["icr"], sector,
                data_available=data["structure_available"],
            ),
            score_croissance(data["cagr_ca"], data["cagr_ebitda"]),
            score_generation_cash(
                data["fcf_conversion"], data_available=data["fcf_conversion_available"],
            ),
            score_valorisation(
                data["current_ev_ebitda"], data["avg_ev_ebitda_5y"],
                data["current_pe"], data["avg_pe_5y"], data["cagr_ebitda"],
                data_available=data["valuation_available"],
            ),
            score_dynamique_recente(
                data["ecart_pct_ma200"], data["quarterly_yoy_growth_ca"], data["cagr_ca"],
            ),
            score_actualite_recente(news),
        ]
    composite = compute_composite(factors)

    valuation_targets = estimate_valuation_targets(data, cost_of_capital, cost_of_equity, risk_free_rate)

    graham_defensive = compute_graham_defensive_badge(data, data["is_financial"], data["is_trust"])

    entry = {
        "ticker": ticker,
        "name": name,
        "index": index_key,
        "also_indices": also_indices or [],
        "sector": sector,
        "sector_profile": sector_risk_profile(sector),
        "is_financial": data["is_financial"],
        "is_trust": data["is_trust"],
        "score": composite,
        "score_raw": composite,
        "score_recalibrated": False,
        "interpretation": interpret(composite),
        "factors": [
            {"name": f.name, "score": f.score, "weight": f.weight, "raw_value": f.raw_value}
            for f in factors
        ],
        "news": news,
        "current_price": data["current_price"],
        "fair_value": valuation_targets["fair_value"],
        "entry_price": valuation_targets["entry_price"],
        "exit_price": valuation_targets["exit_price"],
        "wacc": cost_of_capital,
        "stage": data.get("stage"),
        "stage_label": data.get("stage_label", "Neutre"),
        "volume_confirme": data.get("volume_confirme", False),
        "graham_defensive": graham_defensive,
        "dividend_streak_years": data.get("dividend_streak_years", 0),
        "financial_analysis_html": financial_analysis_html,
        "financial_analysis_quarter": financial_analysis_quarter,
        "latest_quarter_date": current_quarter,
    }
    entry["_price_history_daily"] = data["_price_history_daily"]
    entry["_volume_history_daily"] = data["_volume_history_daily"]
    entry["_dividend_history"] = data["_dividend_history"]
    devise_indice = INDEX_CURRENCY.get(index_key)
    devise_cotation = data.get("quote_currency")
    taux = (fetch_fx_rate(devise_cotation, devise_indice)
            if devise_cotation and devise_cotation != devise_indice else 1.0)
    return convertit_prix_entree(entry, devise_cotation, devise_indice, taux)


def _attach_alerts_and_update_history(companies: list[dict]) -> tuple[list[dict], list[tuple]]:
    """Calcule les alertes de chaque entreprise à partir de son historique
    et enregistre le score du jour. Dégrade vers alerts=[] pour toutes les
    entreprises si l'historique est illisible/inscriptible — ne doit
    jamais faire échouer la publication du score déjà calculé. Renvoie
    (newly_triggered_entree, newly_triggered_major_news) :
    - newly_triggered_entree : entreprises dont le signal "entree" vient
      d'apparaître aujourd'hui (absent des alertes de la veille) ;
    - newly_triggered_major_news : liste de (entreprise, alerte) pour
      chaque actu "actu_majeure" nouvellement signalée aujourd'hui (une
      entreprise peut en avoir plusieurs le même jour, rare mais possible).
    ([], []) si rien de nouveau ou en cas d'échec, jamais d'exception."""
    for company in companies:
        company["alerts"] = []
    newly_triggered_entree = []
    newly_triggered_major_news = []
    try:
        history = load_indices_history()
        previous_alert_kinds = load_previous_alert_kinds()
        previous_alerted_news_links = load_previous_alerted_news_links()
        today_str = datetime.today().strftime("%Y-%m-%d")
        new_entries = []
        for company in companies:
            ticker_history = [e for e in history if e["ticker"] == company["ticker"]]
            company["alerts"] = compute_company_alerts(
                company["ticker"], company["score_raw"], company["current_price"],
                company["entry_price"], ticker_history,
                news_items=company.get("news", []), stage_label=company.get("stage_label"),
                score_recalibrated=company.get("score_recalibrated", True),
                score=company.get("score"),
            )
            today_kinds = {a["kind"] for a in company["alerts"]}
            if "entree" in today_kinds and "entree" not in previous_alert_kinds.get(company["ticker"], set()):
                newly_triggered_entree.append(company)
            # L'alerte "actu_majeure" reste affichée tant que l'actu est
            # pertinente (voir compute_company_alerts), mais ne doit
            # déclencher un email qu'une seule fois par actu — dédoublonnage
            # par lien fait ici, pas dans compute_company_alerts, pour ne
            # pas faire disparaître l'alerte de l'affichage une fois mailée.
            already_alerted_links = previous_alerted_news_links.get(company["ticker"], set())
            for alert in company["alerts"]:
                if alert["kind"] == "actu_majeure" and alert.get("link") not in already_alerted_links:
                    newly_triggered_major_news.append((company, alert))
            new_entries.append({
                "date": today_str, "ticker": company["ticker"], "composite": company["score"],
                "composite_raw": company["score_raw"],
                "sentiment": _sentiment_factor_score(company),
            })
        append_indices_history(new_entries)
    except Exception as e:
        print(f"Erreur historique/alertes Indices : {e}")
        return [], []
    return newly_triggered_entree, newly_triggered_major_news


# Même serveur/couple de secrets GitHub Actions que gold_score.py
# (SMTP_USER/SMTP_PASSWORD) — voir .github/workflows/indices.yml.
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587
SITE_BASE_URL = "https://alexandreauq.github.io/analyse-or/"


def _entry_alert_detail(company: dict) -> str:
    """Texte de l'alerte "entree" elle-même (déjà rédigé par
    compute_company_alerts) — plutôt que de reformuler la condition
    séparément et risquer une divergence avec ce qui est réellement
    affiché sur le site."""
    for alert in company.get("alerts", []):
        if alert.get("kind") == "entree":
            return alert.get("detail", "")
    return ""


ENTRY_ALERT_NEWS_COUNT = 2  # nombre d'actus récentes reprises dans l'email


def _entry_alert_context(company: dict) -> str:
    """Contexte du signal : dynamique récente (prix/trimestre, déjà
    calculée pour le facteur du même nom) + les actus les plus fraîches
    déjà résumées (fetch_news/summarize_news_item) — pas une affirmation
    qu'une actu précise a "causé" le signal (c'est un seuil mécanique
    score + prix), seulement le contexte disponible pour l'interpréter."""
    parts = []
    dynamique = next(
        (f for f in company.get("factors", []) if f.get("name") == "Dynamique récente"), None
    )
    if dynamique and dynamique.get("raw_value"):
        parts.append(
            f'<p style="color:#edeef3;font-size:13px;line-height:1.6;margin:0 0 14px;">'
            f'{dynamique["raw_value"]}</p>'
        )
    stage_label = company.get("stage_label")
    if stage_label is not None:
        volume_suffix = " (volume confirmé)" if company.get("volume_confirme") else ""
        parts.append(
            f'<p style="color:#edeef3;font-size:13px;line-height:1.6;margin:0 0 14px;">'
            f'Phase Weinstein : {stage_label}{volume_suffix}</p>'
        )
    recent_news = [n for n in company.get("news", []) if n.get("summary")][:ENTRY_ALERT_NEWS_COUNT]
    for n in recent_news:
        meta = " · ".join(part for part in (n.get("source"), n.get("date")) if part)
        parts.append(
            f'<p style="margin:0 0 14px;padding:10px 14px;background:#1b1d25;'
            f'border-left:3px solid #2a2d38;font-family:Arial,sans-serif;">'
            f'<strong style="color:#edeef3;font-size:13px;">{n["title"]}</strong><br>'
            f'<span style="color:#8a90a3;font-size:11px;">{meta}</span><br>'
            f'<span style="color:#8a90a3;font-size:12px;line-height:1.5;">{n["summary"]}</span></p>'
        )
    return "".join(parts)


def _entry_alert_item_html(company: dict) -> str:
    """Carte compacte d'un signal "entree" pour le digest groupé (pas un
    email autonome) — mêmes données que l'ancien email par entreprise,
    condensées."""
    index_name = INDEX_NAMES.get(company.get("index"), company.get("index", ""))
    currency_symbol = CURRENCY_SYMBOL.get(INDEX_CURRENCY.get(company.get("index"), "EUR"), "€")
    score = company["score"]
    score_color = "#b99a68" if score >= 0 else "#a35540"
    detail = _entry_alert_detail(company)
    context_html = _entry_alert_context(company)
    fiche_url = f"{SITE_BASE_URL}#indices/{company['ticker']}"

    return f"""
        <div style="background:#1b1d25;border:1px solid #2a2d38;border-radius:10px;padding:18px 20px;margin:0 0 14px;">
          <p style="color:#8a90a3;font-size:11px;letter-spacing:0.06em;text-transform:uppercase;margin:0 0 6px;">{index_name}</p>
          <h2 style="color:#edeef3;font-size:16px;font-weight:bold;margin:0 0 2px;">{company['name']}
            <span style="color:#8a90a3;font-weight:normal;font-size:12px;">({company['ticker']})</span>
          </h2>
          <p style="color:{score_color};font-size:22px;font-weight:bold;margin:6px 0 8px;">{score:+.1f}</p>
          <p style="color:#8a90a3;font-size:12px;line-height:1.5;margin:0 0 10px;">{detail}</p>
          <table style="width:100%;border-collapse:collapse;margin:0 0 10px;">
            <tr>
              <td style="padding:3px 0;color:#8a90a3;font-size:12px;font-family:Arial,sans-serif;">Cours actuel</td>
              <td style="padding:3px 0;color:#edeef3;font-size:12px;font-family:Arial,sans-serif;text-align:right;">{company['current_price']:.2f} {currency_symbol}</td>
            </tr>
            <tr>
              <td style="padding:3px 0;color:#8a90a3;font-size:12px;font-family:Arial,sans-serif;">Repère d'entrée / sortie</td>
              <td style="padding:3px 0;color:#edeef3;font-size:12px;font-family:Arial,sans-serif;text-align:right;">{company['entry_price']:.2f} {currency_symbol} / {company['exit_price']:.2f} {currency_symbol}</td>
            </tr>
          </table>
          {f'''<p style="color:#8a90a3;font-size:11px;letter-spacing:0.06em;text-transform:uppercase;margin:0 0 8px;">
            Pourquoi ce signal ?
          </p>
          {context_html}''' if context_html else ''}
          <a href="{fiche_url}" style="color:#b99a68;font-size:12px;font-weight:bold;text-decoration:none;">Voir la fiche complète →</a>
        </div>"""


def _find_news_item_by_link(company: dict, link: str) -> dict | None:
    for item in company.get("news", []):
        if item.get("link") == link:
            return item
    return None


def _major_news_alert_item_html(company: dict, alert: dict) -> str:
    """Carte compacte d'une actu majeure pour le digest groupé (pas un
    email autonome)."""
    index_name = INDEX_NAMES.get(company.get("index"), company.get("index", ""))
    news_item = _find_news_item_by_link(company, alert.get("link", "")) or {}
    sentiment = news_item.get("sentiment", 0)
    sentiment_label = {-1: "Défavorable", 0: "Neutre", 1: "Favorable"}.get(sentiment, "Neutre")
    sentiment_color = {-1: "#a35540", 0: "#8a90a3", 1: "#b99a68"}.get(sentiment, "#8a90a3")
    meta = " · ".join(part for part in (news_item.get("source"), alert.get("date")) if part)
    fiche_url = f"{SITE_BASE_URL}#indices/{company['ticker']}"

    return f"""
        <div style="background:#1b1d25;border:1px solid #2a2d38;border-radius:10px;padding:18px 20px;margin:0 0 14px;">
          <p style="color:#8a90a3;font-size:11px;letter-spacing:0.06em;text-transform:uppercase;margin:0 0 6px;">{company['name']} ({index_name})</p>
          <span style="display:inline-block;background:{sentiment_color};color:#15161c;
             font-size:10px;font-weight:bold;padding:2px 9px;border-radius:999px;margin:0 0 8px;">
            {sentiment_label}
          </span>
          <h2 style="color:#edeef3;font-size:15px;font-weight:bold;margin:6px 0 4px;line-height:1.3;">{alert['title']}</h2>
          <p style="color:#8a90a3;font-size:11px;margin:0 0 8px;">{meta}</p>
          <p style="color:#edeef3;font-size:12px;line-height:1.5;margin:0 0 10px;">{alert['detail']}</p>
          <a href="{fiche_url}" style="color:#b99a68;font-size:12px;font-weight:bold;text-decoration:none;">Voir la fiche complète →</a>
        </div>"""


def build_daily_digest_email_html(
    newly_triggered_entree: list[dict], newly_triggered_major_news: list[tuple],
) -> str:
    """Un seul email regroupant tous les signaux "entree" et toutes les
    actus majeures nouvellement déclenchés au run du jour — remplace
    l'ancien envoi d'un email par entreprise/actu pour éviter d'inonder la
    boîte mail (jusqu'à un email par société suivie auparavant)."""
    entree_html = "".join(_entry_alert_item_html(c) for c in newly_triggered_entree)
    news_html = "".join(_major_news_alert_item_html(c, a) for c, a in newly_triggered_major_news)

    entree_section = f"""
        <p style="color:#8a90a3;font-size:11px;letter-spacing:0.06em;text-transform:uppercase;margin:24px 0 12px;">
          Signaux d'entrée ({len(newly_triggered_entree)})
        </p>
        {entree_html}""" if newly_triggered_entree else ""

    news_section = f"""
        <p style="color:#8a90a3;font-size:11px;letter-spacing:0.06em;text-transform:uppercase;margin:24px 0 12px;">
          Actus majeures ({len(newly_triggered_major_news)})
        </p>
        {news_html}""" if newly_triggered_major_news else ""

    return f"""
    <html><body style="background:#15161c;margin:0;padding:0;">
      <div style="max-width:560px;margin:0 auto;padding:32px 24px;font-family:Arial,Helvetica,sans-serif;">
        <p style="color:#8a90a3;font-size:11px;letter-spacing:0.08em;text-transform:uppercase;margin:0 0 6px;">
          Indices — Résumé quotidien
        </p>
        <h1 style="color:#edeef3;font-size:22px;font-weight:bold;margin:0 0 4px;">
          {len(newly_triggered_entree)} signal d'entrée · {len(newly_triggered_major_news)} actu majeure
        </h1>
        {entree_section}
        {news_section}
        <p style="color:#8a90a3;font-size:11px;line-height:1.5;margin:32px 0 0;">
          Résumé quotidien automatique — pas un conseil d'investissement.
        </p>
      </div>
    </body></html>
    """


def send_daily_digest_email(
    newly_triggered_entree: list[dict], newly_triggered_major_news: list[tuple],
) -> bool:
    """Envoie un unique email quotidien regroupant tous les signaux
    "entree" et toutes les actus majeures nouvellement déclenchés
    (remplace un email par société/actu). Ignoré silencieusement (avec un
    message) si les identifiants SMTP ne sont pas configurés ou si les
    deux listes sont vides — jamais d'exception, même contrat que
    gold_score.send_email."""
    if not newly_triggered_entree and not newly_triggered_major_news:
        return False
    smtp_user = os.environ.get("SMTP_USER")
    smtp_password = os.environ.get("SMTP_PASSWORD")
    mail_to = os.environ.get("MAIL_TO") or smtp_user
    if not smtp_user or not smtp_password:
        print("\n(Envoi du résumé quotidien ignoré : SMTP_USER / SMTP_PASSWORD non configurés.)")
        return False

    subject_parts = []
    if newly_triggered_entree:
        subject_parts.append(f"{len(newly_triggered_entree)} signal d'entrée")
    if newly_triggered_major_news:
        subject_parts.append(f"{len(newly_triggered_major_news)} actu majeure")
    subject = "Résumé Indices — " + ", ".join(subject_parts)

    try:
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as server:
            server.starttls()
            server.login(smtp_user, smtp_password)
            msg = MIMEMultipart("mixed")
            msg["Subject"] = subject
            msg["From"] = smtp_user
            msg["To"] = mail_to
            msg.attach(MIMEText(
                build_daily_digest_email_html(newly_triggered_entree, newly_triggered_major_news), "html",
            ))
            server.sendmail(smtp_user, [mail_to], msg.as_string())
        print(f"\nRésumé quotidien envoyé à {mail_to} ({subject})")
        return True
    except Exception as e:
        print(f"Erreur envoi du résumé quotidien : {e}")
        return False


def _compute_health_summary(companies: list[dict]) -> dict:
    """Résumé de complétude du run : combien d'entreprises attendues
    (COMPANIES) ont effectivement un résultat dans `companies`, et
    lesquelles manquent. Une entreprise qui lève une exception dans la
    boucle de main() est silencieusement absente de `companies` — sans
    ce résumé, une panne partielle (ex : 2 entreprises sur 5 disparues)
    ne serait visible qu'en comptant les lignes à la main."""
    expected_tickers = [c["ticker"] for c in COMPANIES]
    returned_tickers = {c["ticker"] for c in companies}
    missing_tickers = [t for t in expected_tickers if t not in returned_tickers]
    return {
        "expected": len(expected_tickers),
        "returned": len(companies),
        "missing_tickers": missing_tickers,
    }


def _merge_etf_entries(companies: list[dict], etf_companies: list[dict]) -> list[dict]:
    """Fusionne les entrees ETF dans la liste finale -- a n'appeler
    qu'APRES recalibrate_scores_by_profile/_attach_alerts_and_update_history/
    _compute_health_summary (voir Tache 6 du plan ETF) : ces trois
    fonctions font des acces directs a des cles absentes d'une entree
    ETF (score, score_raw, entry_price) et leveraient une KeyError."""
    return companies + etf_companies


_REPO_ROOT = os.path.dirname(os.path.abspath(__file__))


def _git_commit_and_push(ticker: str) -> None:
    """Commit + push docs/indices.json depuis le repertoire du depot
    (indices_score.py est a sa racine). git pull --rebase --autostash
    d'abord : le run quotidien (indices.yml) peut avoir pousse entre le
    moment ou generate_one a lu le fichier et celui ou il le reecrit --
    meme precaution que la section "Publier" de indices.yml/daily.yml.
    N'importe quelle etape qui echoue leve CalledProcessError, remonte
    tel quel a l'appelant (generate_one ne catch pas cette exception :
    une regeneration non publiee doit etre visible dans les logs, pas
    silencieusement avalee)."""
    subprocess.run(["git", "pull", "--rebase", "--autostash"],
                    cwd=_REPO_ROOT, check=True, timeout=60,
                    capture_output=True, text=True)
    subprocess.run(["git", "add", "docs/indices.json"],
                    cwd=_REPO_ROOT, check=True, timeout=30,
                    capture_output=True, text=True)
    resultat = subprocess.run(["git", "diff", "--staged", "--quiet"],
                               cwd=_REPO_ROOT, timeout=30,
                               capture_output=True, text=True)
    if resultat.returncode == 0:
        return  # rien a committer (le contenu patche est identique a l'existant)
    subprocess.run(
        ["git", "commit", "-m", f"Analyse financiere a la demande : {ticker}"],
        cwd=_REPO_ROOT, check=True, timeout=30,
        capture_output=True, text=True)
    subprocess.run(["git", "push"], cwd=_REPO_ROOT, check=True, timeout=60,
                    capture_output=True, text=True)


def generate_one(ticker: str) -> dict:
    """Génère (ou renvoie le cache existant pour) financial_analysis_html
    pour UN SEUL ticker -- voir le mode CLI --generate-one, appelé par
    la route FastAPI de assistant_ia via un sous-processus (le module
    reste ainsi "lecture seule" pour ses propres besoins). Ne lève
    jamais d'exception liée au contenu (ticker inconnu, échec Opus) --
    toujours {"html": ..., "genere": bool} ; une erreur git réelle,
    elle, remonte (voir _git_commit_and_push)."""
    try:
        with open(OUTPUT_JSON_PATH, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except Exception:
        return {"html": None, "genere": False}

    companies = payload.get("companies", [])
    entry = next((c for c in companies if c.get("ticker") == ticker), None)
    if entry is None:
        return {"html": None, "genere": False}

    # fetch_company_financials (contrairement a fetch_risk_free_rate /
    # fetch_fx_rate_to_usd) n'a pas le contrat "ne leve jamais" -- une
    # panne reseau yfinance (constate en verification manuelle :
    # CertificateVerifyError) remonterait sinon telle quelle et casserait
    # le contrat de generate_one (jamais d'exception liee au contenu),
    # ce dont depend le parsing du JSON stdout par la route FastAPI
    # (Task 6). Meme filet que la boucle de main() autour de
    # build_company_entry : une panne ici retombe sur le HTML en cache,
    # pas sur un crash du sous-processus.
    try:
        data = fetch_company_financials(ticker)
        current_quarter = data["latest_quarter_date"]
        if current_quarter is None:
            return {"html": entry.get("financial_analysis_html"), "genere": False}
        if current_quarter == entry.get("financial_analysis_quarter") \
                and entry.get("financial_analysis_html"):
            return {"html": entry["financial_analysis_html"], "genere": False}

        currency = INDEX_CURRENCY.get(entry.get("index"), "EUR")
        fetched_rate = fetch_risk_free_rate(RISK_FREE_SERIES_BY_CURRENCY.get(currency, FRED_RISK_FREE_SERIES))
        risk_free_rate = fetched_rate if fetched_rate is not None else load_risk_free_rate_cache().get(currency)
        fx_rate_to_usd = fetch_fx_rate_to_usd(currency)

        market_cap = (
            data["current_price"] * data["shares_outstanding"]
            if data["current_price"] is not None else None
        )
        wacc = estimate_wacc(
            risk_free_rate, data["beta"], market_cap, data["total_debt"], data["tax_rate"],
            fx_rate_to_usd, data.get("implied_cost_of_debt"),
        )
        cost_of_capital = wacc if wacc is not None else COST_OF_CAPITAL_PROXY
        ratios_summary = build_ratios_summary(data, cost_of_capital)

        generated = generate_financial_analysis(entry["name"], data["financial_context"], ratios_summary, ticker=ticker)
    except Exception as e:
        # sys.stderr, pas stdout : le seul stdout de --generate-one est le
        # json.dumps(...) final, lu tel quel par la route FastAPI (Task 6) --
        # une ligne d'erreur devant casserait son json.loads(stdout).
        print(f"Erreur generation a la demande pour {ticker} : {e}", file=sys.stderr)
        return {"html": entry.get("financial_analysis_html"), "genere": False}

    if generated is None:
        return {"html": entry.get("financial_analysis_html"), "genere": False}

    entry["financial_analysis_html"] = generated
    entry["financial_analysis_quarter"] = current_quarter
    entry["latest_quarter_date"] = current_quarter
    with open(OUTPUT_JSON_PATH, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, allow_nan=False)
    _git_commit_and_push(ticker)
    return {"html": generated, "genere": True}


def main(target_markets: set[str] | None = None) -> None:
    # Un taux sans risque par devise (voir RISK_FREE_SERIES_BY_CURRENCY) —
    # un seul appel FRED par devise pour tout le run, pas par entreprise.
    # Repli sur le dernier taux connu en cas d'echec (audit 2026-10-02,
    # critique n°2) : une panne FRED transitoire ne doit plus faire
    # retomber TOUTES les societes d'une devise sur COST_OF_CAPITAL_PROXY
    # (8%, une valeur generique) au lieu du dernier taux reellement
    # observe -- voir load_risk_free_rate_cache pour le detail.
    _risk_free_rate_cache = load_risk_free_rate_cache()
    risk_free_rate_by_currency = {}
    for currency, series_id in RISK_FREE_SERIES_BY_CURRENCY.items():
        fetched = fetch_risk_free_rate(series_id)
        risk_free_rate_by_currency[currency] = (
            fetched if fetched is not None else _risk_free_rate_cache.get(currency)
        )
    save_risk_free_rate_cache({
        currency: rate for currency, rate in risk_free_rate_by_currency.items()
        if rate is not None
    })
    # Un taux de change vers USD par devise (voir FX_TICKER_TO_USD) — un
    # seul appel par devise pour tout le run, même schéma que le taux sans
    # risque. Sert uniquement à la prime de taille du WACC (voir
    # estimate_cost_of_equity), pas au reste de l'analyse.
    fx_rate_by_currency = {
        currency: fetch_fx_rate_to_usd(currency)
        for currency in set(INDEX_CURRENCY.values())
    }
    previous_analyses = load_previous_company_analyses()
    # Decoupage en creneaux cron sequentiels (indices.yml) : target_markets
    # restreint CE run-ci a un sous-ensemble de marches (ex. seulement
    # TSX60/ASX200/RUSSELL2000) -- None = univers complet, comportement
    # legacy inchange (appel direct, generate_one, ou run sans --markets).
    companies_to_refresh = (
        [c for c in COMPANIES if c["index"] in target_markets]
        if target_markets else COMPANIES
    )
    companies, _checkpoint_tickers = _load_indices_checkpoint(target_markets)
    if _checkpoint_tickers:
        print(f"Reprise sur checkpoint : {len(_checkpoint_tickers)} entreprises deja "
              "traitees ce run-ci (meme jour, meme perimetre), non refaites.", flush=True)
        companies_to_refresh = [
            c for c in companies_to_refresh if c["ticker"] not in _checkpoint_tickers
        ]
    _debut_boucle = time.monotonic()
    for _i, company in enumerate(companies_to_refresh, start=1):
        try:
            currency = INDEX_CURRENCY.get(company["index"], "EUR")
            risk_free_rate = risk_free_rate_by_currency.get(currency)
            fx_rate_to_usd = fx_rate_by_currency.get(currency)
            companies.append(
                build_company_entry(
                    company["ticker"], company["name"], risk_free_rate, previous_analyses,
                    index_key=company["index"], also_indices=company.get("also_indices"),
                    fx_rate_to_usd=fx_rate_to_usd,
                )
            )
        except Exception as e:
            # Trace complète en plus du message (pas juste str(e)) : un
            # message générique comme "list index out of range" (IndexError
            # brut, pas une KeyError volontaire de get_row) ne dit ni où ni
            # pourquoi — insuffisant pour diagnostiquer un vrai bug de code
            # plutôt qu'une donnée manquante (trouvé en production : Axon
            # Enterprise, cause réelle invisible sans la trace).
            print(f"Erreur pour {company['ticker']} ({company['name']}) : {e}")
            traceback.print_exc()
        # Progression periodique (flush=True, sinon invisible dans les logs
        # GitHub Actions avant la fin du job) -- ajoute suite aux runs tues
        # a 6h00 pile du 2026-11-18 au 2026-11-28 (TSX60/ASX200/RUSSELL2000
        # ~2150 entreprises en sequentiel, sans parallelisme reseau --
        # voir plus bas pourquoi) : sans ce repere, un run B qui depasserait
        # encore 6h ne dirait pas OU il passe le plus de temps.
        if _i % INDICES_CHECKPOINT_INTERVAL == 0 or _i == len(companies_to_refresh):
            _ecoule = time.monotonic() - _debut_boucle
            print(f"Progression : {_i}/{len(companies_to_refresh)} entreprises traitees "
                  f"({_ecoule/60:.1f} min ecoulees)", flush=True)
            # Checkpoint (voir INDICES_CHECKPOINT_PATH) : perdre au plus
            # INDICES_CHECKPOINT_INTERVAL entreprises sur un crash, pas tout
            # le run -- voir le commentaire de la constante.
            _save_indices_checkpoint(companies, target_markets)

    if target_markets:
        # recalibrate_scores_by_profile/_attach_alerts_and_update_history/
        # _compute_health_summary (plus bas) calculent des percentiles et
        # des comparaisons sur TOUTE la population de "companies" -- si ce
        # run-ci ne rafraichissait que target_markets, leur passer un
        # sous-ensemble fausserait ces calculs (groupe de pairs incomplet,
        # pas juste des entreprises "manquantes"). On complete donc avec
        # la derniere entree connue de chaque marche non rafraichi ce
        # run-ci, lue dans le docs/indices.json existant (potentiellement
        # vieux d'un jour pour ces marches-la -- c'est le compromis assume
        # du decoupage en deux creneaux, voir indices.yml).
        fresh_tickers = {c["ticker"] for c in companies}
        try:
            with open(OUTPUT_JSON_PATH, "r", encoding="utf-8") as fh:
                _previous_payload = json.load(fh)
            stale_companies = [
                c for c in _previous_payload.get("companies", [])
                if not c.get("is_etf") and c["ticker"] not in fresh_tickers
            ]
        except Exception:
            # Premier run partiel sans fichier existant, ou fichier illisible :
            # pas de reprise possible, ce run-ci sera juste incomplet pour les
            # marches non rafraichis (mieux que planter).
            stale_companies = []
        companies = companies + stale_companies

    # ETF (voir Tache 6 du plan ETF) : construits dans une liste separee
    # (etf_companies) et fusionnes dans companies seulement apres
    # recalibrate_scores_by_profile/_attach_alerts_and_update_history/
    # _compute_health_summary -- ces trois fonctions font des acces directs
    # a des cles absentes d'une entree ETF et leveraient une KeyError si une
    # entree ETF s'y trouvait avant la fusion.
    # Recupere une seule fois ici (au lieu de l'appel plus bas, pres de
    # price_history_entries) pour pouvoir en extraire la tranche de
    # chaque benchmark avant la fusion des entrees ETF -- un deuxieme
    # appel re-interrogerait yfinance pour les ~19 tickers de benchmark.
    index_price_history = fetch_index_price_history()
    benchmark_history_by_ticker = {}
    for entry in index_price_history:
        benchmark_history_by_ticker.setdefault(entry["ticker"], []).append(entry)

    etf_companies = []
    for etf in ETF_CATALOG:
        try:
            # L'alignement par date reel se fait dans
            # etf_score._align_by_date (appelee par build_etf_entry) --
            # ici on ne fait que selectionner, par ticker, la tranche du
            # benchmark de CET ETF dans l'historique combine de tous les
            # benchmarks (sinon l'alignement par date melangerait les prix
            # d'un autre indice). .get() des deux cotes : un ETF du
            # catalogue sans benchmark_ticker, ou dont le ticker n'a
            # aucune entree dans index_price_history, doit degrader vers
            # None (tracking_difference_pct indisponible) et non lever.
            benchmark_history = benchmark_history_by_ticker.get(etf.get("benchmark_ticker"))
            etf_companies.append(build_etf_entry(etf, benchmark_history))
        except Exception as e:
            print(f"Erreur pour {etf['ticker']} ({etf['name']}) : {e}")
            traceback.print_exc()

    price_history_entries = []
    for c in companies:
        price_history_entries.extend(c.pop("_price_history_daily", []))
    for c in etf_companies:
        price_history_entries.extend(c.pop("_price_history_daily", []))
    price_history_entries.extend(index_price_history)
    update_price_history(price_history_entries)

    # Signal Weinstein+RS pour ibkr_bot (spec 2026-12-03) : lu depuis
    # load_price_history() juste ecrit ci-dessus, PAS depuis
    # price_history_entries -- voir la section "Deviations" du plan
    # d'implementation pour pourquoi (price_history_entries est
    # incomplet pour les marches non rafraichis ce run-ci lors d'un
    # decoupage en creneaux target_markets).
    #
    # Revue finale de branche, constat I4 : seule l'ecriture du fichier
    # etait protegee par un try/except A L'INTERIEUR de la fonction --
    # le calcul pandas lui-meme (classify_weinstein_stage, percentiles...)
    # ne l'etait pas, et une exception non attrapee ici tuerait tout le
    # reste de main() (alertes, recalibration, ecriture de indices.json
    # public) -- meme incident deja vecu une fois (voir commentaire plus
    # haut sur les plantages caches). Ce signal est un a-cote pour
    # ibkr_bot, jamais essentiel au site public : meme motif que les
    # try/except autour de build_company_entry/build_etf_entry plus haut.
    try:
        compute_weinstein_rs_signal(companies, load_price_history())
    except Exception as e:
        print(f"Erreur calcul du signal Weinstein+RS : {e}")
        traceback.print_exc()

    volume_history_entries = []
    for c in companies:
        volume_history_entries.extend(c.pop("_volume_history_daily", []))
    update_volume_history(volume_history_entries)

    dividend_history_entries = []
    for c in companies:
        dividend_history_entries.extend(c.pop("_dividend_history", []))
    update_dividend_history(dividend_history_entries)

    recalibrate_scores_by_profile(companies)

    newly_triggered_entree, newly_triggered_major_news = _attach_alerts_and_update_history(companies)

    # _compute_health_summary compare companies a COMPANIES (actions
    # uniquement) : calcule ICI, sur companies encore stock-only, avant la
    # fusion ETF qui suit -- sinon chaque ETF apparaitrait comme un ticker
    # "inattendu", faussant le resume de completude (voir Tache 6 du plan ETF).
    health_summary = _compute_health_summary(companies)

    # Fusion ETF : seulement maintenant, apres recalibrate_scores_by_profile/
    # _attach_alerts_and_update_history/_compute_health_summary -- jamais avant
    # (voir _merge_etf_entries).
    companies = _merge_etf_entries(companies, etf_companies)

    payload = {
        "updated": datetime.today().strftime("%Y-%m-%d"),
        "index_names": INDEX_NAMES,
        "index_currency": INDEX_CURRENCY,
        # Déjà calculé plus haut pour le WACC (une requête FRED par devise
        # pour tout le run) -- publié tel quel pour que le frontend puisse
        # calculer un Sharpe ratio sans le redemander (métriques de risque
        # du portefeuille).
        "risk_free_rate_by_currency": risk_free_rate_by_currency,
        # Niveau du jour de chaque indice (voir fetch_index_prices) — sert
        # de repli côté frontend quand le widget TradingView n'est pas
        # disponible pour un indice (licence de données bloquée en widget
        # gratuit pour Nasdaq/Dow Jones, contrairement à CAC40/DAX).
        "index_prices": fetch_index_prices(),
        "companies": companies,
        "health": health_summary,
        # Liste STATIQUE complete de tous les tickers que main() a vocation
        # a suivre (COMPANIES), independamment du succes/echec du run du
        # jour pour chacun -- distincte de "companies" qui ne contient que
        # les tickers dont le traitement a reussi aujourd'hui (voir le
        # bloc try/except ci-dessus). Sert a ibkr_bot/daily.py pour ne
        # jamais confondre "absent aujourd'hui (panne transitoire)" avec
        # "retire de l'indice" (audit final 2026-10-02, critique n°1) :
        # sans ce champ, une panne de donnees sur un titre detenu
        # declencherait une vraie vente marche a tort.
        "roster": sorted(c["ticker"] for c in COMPANIES),
    }

    # allow_nan=False : derniere ligne de defense (voir le commentaire de
    # dropna() dans fetch_company_financials pour l'incident du
    # 2026-09-19 qui a motive ceci) — si un NaN atteint quand meme ce
    # point, mieux vaut planter ici et laisser l'ancien indices.json
    # valide en place (le step "Publier les donnees" de indices.yml ne
    # s'execute jamais apres un python3 indices_score.py en echec) que
    # publier un JSON invalide qui casse le chargement du site pour tout
    # le monde, silencieusement.
    #
    # Écrit AVANT l'email/le signal-tracking (audit I10) : ces deux effets
    # de bord déterminent "nouveau signal depuis hier" en comparant à CE
    # MÊME docs/indices.json (load_previous_alert_kinds/
    # load_previous_alerted_news_links) -- s'ils s'exécutaient avant cette
    # écriture et qu'une panne survenait entre les deux (ex. fetch_index_prices
    # ci-dessus), l'email serait déjà parti / la position déjà ouverte, mais
    # le fichier qui fait foi pour le dédoublonnage du run suivant ne
    # refléterait jamais ce déclenchement -- même alerte redéclenchée, même
    # email renvoyé en double au run suivant.
    os.makedirs(os.path.dirname(OUTPUT_JSON_PATH), exist_ok=True)
    with open(OUTPUT_JSON_PATH, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2, allow_nan=False)
    # Run complet et publie avec succes : le checkpoint (s'il y en avait un)
    # n'a plus lieu d'etre -- un run FUTUR du meme jour/perimetre ne doit pas
    # le reprendre et sauter a tort un univers deja a jour (voir
    # _clear_indices_checkpoint). Nettoye seulement ICI, apres le json.dump
    # ci-dessus : si celui-ci leve (NaN residuel, meme garde-fou que le
    # commentaire plus haut), le checkpoint reste disponible pour le retry.
    _clear_indices_checkpoint()

    print(f"Données exportées vers : {OUTPUT_JSON_PATH}")
    for c in companies:
        # Decouvert pendant le branchement des ETF (Tache 6, hors perimetre
        # des trois fonctions auditees par le plan) : une entree ETF n'a ni
        # "score" ni "interpretation" -- brancher sur is_etf plutot que de
        # planter main() APRES l'ecriture de indices.json (ce qui coupait
        # silencieusement l'email/signal-tracking/Nikkei du jour).
        if c.get("is_etf"):
            print(f"  {c['ticker']:<8} {c['name']:<20} ETF (prix {c['current_price']:.2f})")
        else:
            print(f"  {c['ticker']:<8} {c['name']:<20} score {c['score']:+.1f}  ({c['interpretation']})")

    send_daily_digest_email(newly_triggered_entree, newly_triggered_major_news)
    update_signal_tracking(companies, newly_triggered_entree)
    update_nikkei_hangseng_price_history(companies)


if __name__ == "__main__":
    _parser = argparse.ArgumentParser()
    _parser.add_argument("--generate-one", metavar="TICKER")
    # Vide/absent = comportement legacy (tout l'univers, un seul run) --
    # voir le decoupage en deux creneaux dans .github/workflows/indices.yml
    # (plafond dur de 6h des runners GitHub-hosted depassé depuis l'ajout
    # de TSX60/ASX200/RUSSELL2000 le 2026-11-14).
    _parser.add_argument("--markets", metavar="M1,M2,...", default="")
    _args = _parser.parse_args()
    if _args.generate_one:
        print(json.dumps(generate_one(_args.generate_one)))
        sys.exit(0)
    _target_markets = {m.strip() for m in _args.markets.split(",") if m.strip()} or None
    main(target_markets=_target_markets)

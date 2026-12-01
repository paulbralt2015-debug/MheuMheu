# MheuMheu — MeuhMeuhTV moderne

Version moderne de **MeuhMeuhTV (MMTV 2.35)**, un logiciel de télévision analogique de 2003. La vidéo à décoder (avec son) est **lue depuis un fichier** par le programme : plus besoin de carte d'acquisition.

- **Toutes les tailles de vidéo** sont acceptées (PAL 576 lignes, HD, largeurs impaires…).
- **Le son est traité à part** : il est lu et converti même si l'image n'est pas décodée, même sans les fichiers de données, et même pour un fichier sans image. Option d'**inversion de spectre** pour décoder un son brouillé de cette façon.
- Lecteur graphique (PySide6) avec image + son synchronisés, ou ligne de commande.

## Installation
    pip install numpy PySide6        # PySide6 seulement pour la fenêtre ; ffmpeg et ffprobe dans le PATH

Les fichiers de données de l'original ne sont **pas** dans ce dépôt. Copie `key.txt`, `chromiclef.fpc` et `violetclef.fpc` (de l'archive MeuhMeuhTV) dans un dossier `data/` à côté des scripts, ou indique-le avec `--res`.

## Utilisation
    python mmtv_app.py play [fichier]                lecteur : image décodée + son
    python mmtv_app.py convert in.mkv out.mp4        fichier décodé (+ son) ; --lossless pour FFV1/FLAC
    python mmtv_app.py convert in.mkv out.wav --audio-only --audio-invert 6000    son seul, spectre inversé
    python mmtv_app.py analyze in.mkv                pourcentage de trames dont la clé est retrouvée
    python mmtv_app.py selftest                      auto-test du noyau (plusieurs tailles)
    python tests/test_synthetic.py --res data        test de bout en bout sur vidéo synthétique

Options communes : `--res DOSSIER`, `--start 0|1` (calage vertical), `--alt` (mode alternatif de l'original), `--no-decode-video` (image telle quelle, le son est traité quand même), `--audio-invert HZ` (porteuse de l'inversion de spectre, 0 = non).

## Source vidéo
Pour que la clé soit retrouvée, les lignes doivent être conservées telles que capturées : **entrelacé, sans désentrelacement ni recadrage**, avec au moins 288 lignes par trame (576 par image). En dessous, certaines des 64 lignes de la signature disparaissent. Au-dessus, la taille est ramenée sur une grille de 288 lignes virtuelles (identité pour du PAL 576).

## Ce qui est vérifié, et ce qui ne l'est pas
- **Vérifié** : le noyau et la chaîne complète lecture → décodage → écriture avec son, sur des vidéos brouillées **synthétiques** (fabriquées avec les mêmes règles) de 720×576, 1280×1080, 641×578 et 1920×1152 : sortie identique à l'original hors les 64 lignes de signature. L'inversion de spectre est réversible.
- **Non vérifié** : le décodage d'un **vrai** signal brouillé (aucun extrait n'était disponible) et la fenêtre du lecteur (PySide6 absent de l'environnement de test).
- **Hypothèses** à confirmer sur de vraies captures : le calage vertical (`--start`), le choix luminance/chrominance pour les tests (les deux sont essayés), le mode `--alt`.
- Le logiciel d'origine ne décodait pas le son : l'inversion de spectre est une option ajoutée ici, sa fréquence porteuse est à régler.

L'analyse du logiciel d'origine (formats des fichiers, algorithme) est dans [docs/ANALYSE.md](docs/ANALYSE.md).

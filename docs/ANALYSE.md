# Analyse de MeuhMeuhTV 2.35

Résultat de l'étude de `MeuhMeuhTV.exe` (C++/MFC, Visual Studio .NET 2002, DirectShow) et de ses fichiers de données. Les adresses sont celles de l'exécutable (base `0x400000`).

## Fichiers de données

### `key.txt`
256 entiers lus avec `fscanf`, chacun réduit à 5 bits (`& 0x1f`) : table de valeurs de 0 à 31 (chargée à `0x40f890`).

### Fichiers `.fpc`
Générés par le programme au premier lancement. Tous commencent par un **en-tête de 19 octets** : `MeuhMeuhTV` + 2 espaces + `0x00` + `201` + 2 espaces + `0x00`.

**`normalpos.fpc`, `accelerepos.fpc`** : 82 369 octets valant 0 ou 1 (82 369 = 287 × 287).

**`chromiclef.fpc`, `violetclef.fpc`** (chargeurs `0x4136b0`, `0x4137b0`) :

| Offset | Taille | Contenu |
|---|---|---|
| 0 | 19 | en-tête |
| 19 | 4 | `P` = 64 (largeur de la fenêtre, refusé sinon) |
| 23 | 4 | `Q` = 213 (chromi) ou 215 (violet) ; contrainte `0 <= Q`, `Q + 64 <= 287` |
| 27 | 32 768 × 10 | enregistrements : signature de 64 bits (deux `uint32`, bas puis haut) + clé de 16 bits |

Les 32 768 clés sont exactement toutes les valeurs 0..32767, les signatures sont toutes distinctes et **triées par ordre strictement décroissant** (valeur 64 bits, partie haute en premier).

**`normalclef.fpc`, `accelereclef.fpc`** (chargeur `0x412e70`) :

| Contenu | |
|---|---|
| en-tête (19 o), `A` (int32 : 125 / 62, égal à `imagemvt_max` / `imagefix_max` du XML), `N` (int32) | |
| `N` mots de 16 bits (clés de 15 bits), classés par tranche puis par cellule | |
| `A` tranches : un entier `cnt` (2, 4… 250 en normal, 4, 8… 248 en accéléré) puis 82 369 octets = nombre de clés de chaque cellule de la grille 287 × 287 | |

La somme de tous les comptes vaut exactement `N`. Le programme construit un tableau de pointeurs vers les listes. Le chemin qui utilise cette grille n'a pas été retrouvé dans le code ; `chromiclef`/`violetclef` sont les seuls utilisés par le décodeur réimplémenté ici.

## Algorithme de décodage (par trame de 287 lignes)

1. **Signature** (`0x412480`). Pour les 64 lignes `Q .. Q+63`, deux tests (`0x412380`, `0x412400`) : une ligne est positive si au plus 20 % de ses échantillons (sur `W/2` mots de 32 bits) sont inférieurs à `0x91`. Le second test lit l'octet 16 bits plus haut dans le mot. Deux masques de 64 bits (première ligne = bit de poids fort). Abandon s'il y a moins de 20 positifs au total.
2. **Repliement** : `A` = paires de bits `11` sur les bits impairs du masque 1 + sur les bits pairs du masque 2 ; `B` = l'inverse. Si `A > B` : signature = (masque 1 & `0x5555…`) | (masque 2 & `0xAAAA…`), sinon (masque 1 & `0xAAAA…`) | (masque 2 & `0x5555…`).
3. **Recherche** : dichotomie exacte dans le tableau de 32 768 signatures (`0x4126f1`), puis lecture de la clé de 15 bits au même indice.
4. **Permutation** (`0x40f2c8`). Départ = `clé >> 7`, pas = `2 × (clé & 0x7f) + 1`. On parcourt `key.txt` 255 fois en circulaire (modulo 256). Pour la position `i` avec la valeur `k` : `sortie[i] = k` à la première occurrence de `k`, sinon `(position précédente de k) + 32` ; puis `précédente[k] = i + 32`. Les 32 valeurs finales de `précédente` complètent les sorties 255..286.
5. **Application** (`0x40f4f5`) : `ligne_sortie[p] = ligne_source[sortie[p]]`, pour `p` de 0 à 286. Les lignes sont des pointeurs dans l'image capturée.
6. Un drapeau de configuration (octet `+0x11`) active un mode alternatif : pour `i` de 200 à 1, si `sortie[i] < 0x21` alors `sortie[i] = sortie[i+1]` (usage non identifié).

## Points non élucidés
- Ce que représentent exactement les deux tests (octets de luminance ou de chrominance selon le format de pixel, champ `+0x4c`).
- Le rôle de la grille 287 × 287 et des `*pos.fpc`.
- Le générateur des `.fpc` (autour de `0x41b02b`).
- Le décalage vertical exact de l'image (`OffsetLigne` du `cadrage.xml`).

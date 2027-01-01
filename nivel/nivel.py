#!/usr/bin/env python3
# nivel.py: el nivel de los embalses de Hondo, al día. Lo lanza cada mañana la tarea programada del repositorio (.github/workflows/nivel.yml).
# Lee el volumen embalsado de fuentes oficiales y públicas y deja nivel.json en la raíz del repositorio; la app lo carga al abrirse y pone
# en cada embalse el dato más nuevo que haya, con su fecha y de dónde sale.
#   1) Boletín hidrológico semanal del Ministerio (MITECO): base de datos BD-Embalses, todos los embalses, un dato por semana (martes).
#   2) Parte diario del SAIH de la Confederación del Guadalquivir (PDF público), sus embalses, un dato al día a las 8:00.
# Cada fuente va por separado: si una falla, se queda lo que hubiera de ella y se sigue con la otra. Nunca se pisa un dato con otro más viejo.
# Solo usa la biblioteca estándar de Python y dos programas del sistema: mdb-export (paquete mdbtools) y pdftotext (paquete poppler-utils).
import csv, datetime, io, json, os, re, shutil, subprocess, sys, tempfile, time, urllib.request, zipfile

AQUI = os.path.dirname(os.path.abspath(__file__))
SALIDA = os.environ.get('NIVEL_SALIDA', os.path.join(AQUI, '..', 'nivel.json'))
TODOS = os.path.join(os.path.dirname(os.path.abspath(SALIDA)), 'todos.json')      # todos los embalses del boletín, tengan mapa en la app o no
MAPA = json.load(open(os.path.join(AQUI, 'mapa.json'), encoding='utf-8'))      # {id del embalse en la app: {"bol": [ámbito, nombre en el boletín], "gq": nombre en el parte del Guadalquivir}}
URL_BOL = 'https://www.miteco.gob.es/content/dam/miteco/es/agua/temas/evaluacion-de-los-recursos-hidricos/boletin-hidrologico/Historico-de-embalses/BD-Embalses.zip'
URL_GQ = 'https://www.chguadalquivir.es/saih/Informes/Situacion_Historica_Embalses.pdf'
CABECERA = {'User-Agent': 'hondo-nivel/1 (tarea diaria de la app Hondo; github.com/Oscar2324233/hondo-datos-1)'}
FUENTES = {'bol': 'Boletín hidrológico semanal del Ministerio (MITECO)', 'gq': 'Parte diario del SAIH del Guadalquivir'}


def baja(url, tope=80_000_000, intentos=3, firma=b''):
    for i in range(intentos):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=CABECERA), timeout=120) as r:
                d = r.read(tope + 1)
            if len(d) > tope:
                raise RuntimeError('demasiado grande: ' + url)
            if not d.startswith(firma):
                raise ValueError('el servidor ha devuelto otra cosa en vez del archivo: ' + url)      # a veces manda una página de error: se reintenta
            return d
        except RuntimeError:
            raise
        except Exception:
            if i == intentos - 1:
                raise
            time.sleep(20 * (i + 1))      # a veces el servidor corta la primera conexión: se espera y se repite


def num(t):
    t = str(t).strip().replace('\u00a0', '')
    if not t:
        return None
    if ',' in t:
        t = t.replace('.', '').replace(',', '.')
    try:
        return float(t)
    except ValueError:
        return None


def fecha_iso(t):
    t = str(t).strip().strip('"')
    for f in ('%Y-%m-%d', '%Y-%m-%d %H:%M:%S', '%m/%d/%y %H:%M:%S', '%m/%d/%Y %H:%M:%S', '%d/%m/%Y', '%m/%d/%y', '%d/%m/%Y %H:%M:%S'):
        try:
            return datetime.datetime.strptime(t, f).strftime('%Y-%m-%d')
        except ValueError:
            pass
    return None


def filas_mdb(mdb):
    """Filas de la tabla del boletín como diccionarios. Con mdb-export (rápido); si no está, con access_parser (lento, solo para probar)."""
    if shutil.which('mdb-export') and shutil.which('mdb-tables'):
        tablas = subprocess.run(['mdb-tables', '-1', mdb], capture_output=True, text=True, check=True).stdout.splitlines()
        tabla = next(t for t in tablas if 'datos embalses' in t.lower())
        p = subprocess.Popen(['mdb-export', '-D', '%Y-%m-%d', '-T', '%Y-%m-%d', mdb, tabla], stdout=subprocess.PIPE, text=True, encoding='utf-8', errors='replace')
        for f in csv.DictReader(p.stdout):
            yield f
        p.wait()
        if p.returncode:
            raise RuntimeError('mdb-export ha fallado')
        return
    from access_parser import AccessParser      # camino de reserva
    db = AccessParser(mdb)
    tabla = next(t for t in db.catalog if 'datos embalses' in t.lower())
    T = db.parse_table(tabla)
    claves = list(T.keys())
    for i in range(len(T[claves[0]])):
        yield {k: T[k][i] for k in claves}


def boletin():
    """{(ámbito, nombre): (fecha, hm3)} con el último dato de cada embalse, y la fecha del boletín más nuevo."""
    z = zipfile.ZipFile(io.BytesIO(baja(URL_BOL, firma=b'PK')))
    nombre = next(n for n in z.namelist() if n.lower().endswith(('.mdb', '.accdb')))
    tmp = tempfile.mkdtemp()
    try:
        mdb = z.extract(nombre, tmp)
        corte = (datetime.date.today() - datetime.timedelta(days=75)).isoformat()
        ult, serie = {}, {}
        hace = (datetime.date.today() - datetime.timedelta(days=440)).isoformat()
        for f in filas_mdb(mdb):
            d = fecha_iso(f.get('FECHA', ''))
            if not d or d < hace:
                continue
            a, c = num(f.get('AGUA_ACTUAL', '')), num(f.get('AGUA_TOTAL', ''))
            if a is not None and a >= 0 and c:
                serie.setdefault((str(f.get('AMBITO_NOMBRE', '')).strip(), str(f.get('EMBALSE_NOMBRE', '')).strip()), {})[d] = (a, c)
            if d < corte:
                continue
            v = num(f.get('AGUA_ACTUAL', ''))
            if v is None or v < 0:
                continue
            k = (str(f.get('AMBITO_NOMBRE', '')).strip(), str(f.get('EMBALSE_NOMBRE', '')).strip())
            if k not in ult or d > ult[k][0]:
                ult[k] = (d, v)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if len(ult) < 200:
        raise RuntimeError('el boletín trae muy pocos embalses: %d' % len(ult))
    return ult, max(d for d, _ in ult.values()), serie


def todos(serie, fb):
    """todos.json: [cuenca, nombre, capacidad, hm3, hm3 una semana antes, hm3 hace un año, id en la app] de cada embalse del boletín más nuevo."""
    dia = datetime.date.fromisoformat(fb)
    ids = {tuple(m['bol']): k for k, m in MAPA.items() if m.get('bol')}

    def cerca(S, dias, margen):      # el dato más próximo a esa fecha; None si no hay ninguno cerca
        q = [(abs((datetime.date.fromisoformat(d) - dia).days + dias), v[0]) for d, v in S.items()]
        m = min(q)
        return round(m[1], 1) if m[0] <= margen else None
    L = [[k[0], k[1], round(S[fb][1], 1), round(S[fb][0], 1), cerca(S, 7, 2), cerca(S, 364, 5), ids.get(k, '')] for k, S in sorted(serie.items()) if fb in S]
    if len(L) < 200:
        raise RuntimeError('muy pocos embalses: %d' % len(L))
    with open(TODOS + '.tmp', 'w', encoding='utf-8') as f:
        json.dump({'v': 1, 'f': fb, 'n': FUENTES['bol'], 'e': L}, f, ensure_ascii=False, separators=(',', ':'))
    os.replace(TODOS + '.tmp', TODOS)
    print('todos.json:', len(L), 'embalses')


def guadalquivir():
    """{NOMBRE: (fecha, hm3, cota)} del parte diario. El parte dice «Datos a Fecha: dd/mm/aa h:mm»."""
    tmp = tempfile.mkdtemp()
    try:
        pdf = os.path.join(tmp, 'p.pdf')
        open(pdf, 'wb').write(baja(URL_GQ, firma=b'%PDF'))
        txt = subprocess.run(['pdftotext', '-layout', pdf, '-'], capture_output=True, text=True, check=True).stdout
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    m = re.search(r'Datos a Fecha:\s*(\d{1,2})/(\d{1,2})/(\d{2,4})', txt)
    if not m:
        raise RuntimeError('el parte no trae la fecha')
    a = int(m.group(3))
    d = datetime.date(a + 2000 if a < 100 else a, int(m.group(2)), int(m.group(1))).isoformat()
    R = {}
    for linea in txt.splitlines():
        # «  12 JÁNDULA (JA) (*)   340,664   325,071   183,013   56,30 …»: cota, capacidad, volumen y % (el número de orden puede faltar)
        q = re.match(r'^\s*(?:\d+\s+)?([A-ZÁÉÍÓÚÜÑ][A-ZÁÉÍÓÚÜÑ0-9 .\-/]*?)\s*(?:\([A-Z]{1,3}\))?\s*(?:\(\*\))?\s+(\d{1,4},\d{2,3})\s+(\d{1,4},\d{2,3})\s+(\d{1,4},\d{2,3})\s+(\d{1,3},\d{1,2})(?:\s|$)', linea)
        if not q:
            continue
        cota, cap, vol, pct = (num(q.group(i)) for i in (2, 3, 4, 5))
        if None in (cota, cap, vol, pct) or cap <= 0 or vol > cap * 1.2 or abs(vol / cap * 100 - pct) > 1.5:
            continue      # la cuenta del propio parte tiene que cuadrar: volumen / capacidad = su porcentaje
        R[re.sub(r'\s+', ' ', q.group(1)).strip()] = (d, vol, cota)
    if len(R) < 20:
        raise RuntimeError('del parte solo salen %d embalses' % len(R))
    return R, d


def main():
    try:
        viejo = json.load(open(SALIDA, encoding='utf-8'))
    except Exception:
        viejo = {}
    E = dict(viejo.get('e') or {})
    F = dict(viejo.get('fuentes') or {})
    ahora = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

    def pon(slug, f, hm3, s, z=None):
        a = E.get(slug)
        if a and a.get('f', '') >= f:
            return      # ya hay uno igual de nuevo o más
        E[slug] = {'f': f, 'hm3': round(hm3, 3), 's': s}
        if z is not None:
            E[slug]['z'] = round(z, 2)

    try:
        B, fb, serie = boletin()
        try:
            todos(serie, fb)
        except Exception as e:
            print('TODOS: se queda el que había:', e)
        n = 0
        for slug, m in MAPA.items():
            k = tuple(m['bol']) if m.get('bol') else None
            if k and k in B:
                pon(slug, B[k][0], B[k][1], 'bol')
                n += 1
        F['bol'] = {'n': FUENTES['bol'], 'f': fb, 'ok': True, 'visto': ahora, 'embalses': n}
        print('boletín del', fb, ':', n, 'embalses de la app de', len(B), 'que trae')
    except Exception as e:
        F['bol'] = dict(F.get('bol') or {'n': FUENTES['bol']}, ok=False, error=str(e)[:200], visto=ahora)
        print('BOLETÍN: no se ha podido leer:', e)

    try:
        G, fg = guadalquivir()
        n = 0
        for slug, m in MAPA.items():
            if m.get('gq') and m['gq'] in G:
                d, v, z = G[m['gq']]
                pon(slug, d, v, 'gq', z)
                n += 1
        F['gq'] = {'n': FUENTES['gq'], 'f': fg, 'ok': True, 'visto': ahora, 'embalses': n}
        print('parte del Guadalquivir del', fg, ':', n, 'embalses de la app de', len(G), 'que trae')
    except Exception as e:
        F['gq'] = dict(F.get('gq') or {'n': FUENTES['gq']}, ok=False, error=str(e)[:200], visto=ahora)
        print('GUADALQUIVIR: no se ha podido leer:', e)

    nuevo = {'v': 1, 'fuentes': F, 'e': {k: E[k] for k in sorted(E)}}
    if nuevo['e'] == (viejo.get('e') or {}) and all((F.get(k) or {}).get('ok') == ((viejo.get('fuentes') or {}).get(k) or {}).get('ok') for k in FUENTES):
        print('sin cambios: no se toca nivel.json')
        return 0
    nuevo['hecho'] = ahora
    with open(SALIDA + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(nuevo, f, ensure_ascii=False, separators=(',', ':'))
    os.replace(SALIDA + '.tmp', SALIDA)
    print('nivel.json:', len(nuevo['e']), 'embalses')
    return 0 if any((F.get(k) or {}).get('ok') for k in FUENTES) else 1


if __name__ == '__main__':
    sys.exit(main())

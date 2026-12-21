r"""
NOESIS · DISPARADOR DE DOS CUENTAS  (v1)
==================================================================
Ventana flotante con DOS botones (COMPRA/CALL y VENTA/PUT) que lanza
la MISMA operacion, al mismo tiempo, en dos cuentas de IQ Option
(la tuya y la de tu primo). Monto individual por cuenta. Registra
cada operacion y su resultado en un CSV, para poder medir el
win-rate real sobre volumen (la fase demo que acordamos).

------------------------------------------------------------------
LEEME ANTES DE TOCAR "REAL"
------------------------------------------------------------------
Los datos de este proyecto (≈8.700 velas, dos ventanas OOS) dan la
prediccion de color en 48.5–49.7%, DEBAJO del break-even (~54%).
Dos cuentas con la misma señal no diversifican: es la misma apuesta
al doble de tamaño, y la perdida esperada se duplica. Este script
arranca en PRACTICE a proposito. No lo pases a REAL hasta tener, en
demo, una muestra grande (200–300 ops) que cruce el 54%. Si no lo
cruza, mejor saberlo con la cuenta de practica.
==================================================================
"""

import os
import csv
import time
import queue
import threading
from datetime import datetime

# ==================================================================
# CONFIG  --  lo que se ajusta a mano
# ==================================================================
MODO = "PRACTICE"        # "PRACTICE" (demo) | "REAL" (dinero real).
                         # Cambialo a "REAL" SOLO despues de las pruebas.
CONFIRMAR_REAL = True    # En REAL, pide confirmacion por operacion.
                         # Poné False para desactivar el cartel.

ACTIVO = os.getenv("IQ_ACTIVO", "EURUSD-OTC")
DURACION_MIN = 1         # 60s = 1 minuto (binarias turbo)

MONTO_1_DEFAULT = 1.0    # monto por defecto cuenta 1 (la tuya)
MONTO_2_DEFAULT = 1.0    # monto por defecto cuenta 2 (tu primo)

LOG_PATH = "noesis_operaciones.csv"

# Credenciales desde .env (NUNCA hardcodeadas):
#   IQ_EMAIL / IQ_PASSWORD        -> cuenta 1
#   IQ_EMAIL_2 / IQ_PASSWORD_2    -> cuenta 2 (primo)


# ==================================================================
# CONEXION
# ==================================================================
def _conectar(email, password, etiqueta):
    from iqoptionapi.stable_api import IQ_Option
    Iq = IQ_Option(email, password)
    Iq.connect()
    if not Iq.check_connect():
        print(f"[{etiqueta}] no conecto")
        return None
    Iq.change_balance(MODO)   # PRACTICE o REAL
    print(f"[{etiqueta}] conectada en {MODO}")
    return Iq


def _reconectar_si_hace_falta(Iq):
    try:
        if Iq is not None and not Iq.check_connect():
            Iq.connect()
            if Iq.check_connect():
                Iq.change_balance(MODO)
    except Exception:
        pass
    return Iq is not None and Iq.check_connect()


# ==================================================================
# LOG DE OPERACIONES
# ==================================================================
_log_lock = threading.Lock()


def _init_log():
    if not os.path.exists(LOG_PATH):
        with open(LOG_PATH, "w", newline="") as f:
            csv.writer(f).writerow([
                "fecha_hora", "modo", "direccion", "cuenta",
                "monto", "order_id", "resultado", "ganancia",
            ])


def _log_fila(fila):
    with _log_lock:
        with open(LOG_PATH, "a", newline="") as f:
            csv.writer(f).writerow(fila)


# ==================================================================
# EJECUCION DE ORDENES
# ==================================================================
def _buy_una(Iq, etiqueta, monto, accion, activo):
    """Lanza una binaria en una cuenta. accion: 'call' o 'put'.
    Devuelve (ok, order_id)."""
    try:
        if not _reconectar_si_hace_falta(Iq):
            return False, None
        ok, order_id = Iq.buy(float(monto), activo, accion, DURACION_MIN)
        return bool(ok), order_id
    except Exception as e:
        print(f"[{etiqueta}] error al operar: {e}")
        return False, None


def disparar(cuentas, accion, montos, activo, cola_resultados, notificar):
    """Lanza 'accion' en 'activo' en todas las cuentas EN PARALELO (lo
    mas simultaneo posible: un hilo por cuenta arrancados juntos)."""
    ahora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    resultados = {}
    hilos = []

    def tarea(idx):
        Iq, etq = cuentas[idx]
        ok, oid = _buy_una(Iq, etq, montos[idx], accion, activo)
        resultados[idx] = (ok, oid)

    for i in range(len(cuentas)):
        h = threading.Thread(target=tarea, args=(i,), daemon=True)
        hilos.append(h)
    for h in hilos:
        h.start()
    for h in hilos:
        h.join(timeout=8)

    lanzadas = 0
    for i, (Iq, etq) in enumerate(cuentas):
        ok, oid = resultados.get(i, (False, None))
        direccion = "COMPRA" if accion == "call" else "VENTA"
        _log_fila([ahora, MODO, direccion, etq, montos[i],
                   oid if oid else "", "PENDIENTE" if ok else "FALLO", ""])
        if ok and oid:
            lanzadas += 1
            # poller de resultado en segundo plano
            threading.Thread(
                target=_esperar_resultado,
                args=(Iq, etq, oid, direccion, montos[i], ahora, cola_resultados),
                daemon=True,
            ).start()
    notificar(f"{'COMPRA' if accion=='call' else 'VENTA'} · {lanzadas}/{len(cuentas)} cuentas")


def _esperar_resultado(Iq, etq, order_id, direccion, monto, ahora, cola):
    """Bloquea hasta el vencimiento y registra win/loss + ganancia."""
    try:
        res = Iq.check_win_v4(order_id)
        # check_win_v4 suele devolver (estado, ganancia); toleramos variantes
        if isinstance(res, (tuple, list)):
            estado = str(res[0])
            ganancia = res[1] if len(res) > 1 else ""
        else:
            ganancia = res
            estado = "win" if (isinstance(res, (int, float)) and res > 0) else "loose"
        estado = estado.lower()
        if "win" in estado:
            r = "WIN"
        elif "eq" in estado or "draw" in estado:
            r = "EMPATE"
        else:
            r = "LOSS"
        _log_fila([ahora, MODO, direccion, etq + " (result)", monto,
                   order_id, r, ganancia])
        cola.put((etq, r, ganancia))
    except Exception as e:
        print(f"[{etq}] no pude leer resultado {order_id}: {e}")


# ==================================================================
# VENTANA FLOTANTE
# ==================================================================
def construir_ventana(cuentas, cola_resultados):
    import tkinter as tk
    from tkinter import font as tkfont, messagebox, ttk

    ACTIVOS_COMUNES = ["EURUSD-OTC", "GBPUSD-OTC", "AUDCAD-OTC", "USDJPY-OTC",
                       "EURJPY-OTC", "EURGBP-OTC", "USDCHF-OTC", "NZDUSD-OTC"]

    es_real = (MODO == "REAL")
    COL_BG = "#161616"
    COL_CALL = "#00c853"; COL_PUT = "#d50000"
    COL_MODO = "#d50000" if es_real else "#00994d"

    win = tk.Tk()
    win.title("Noesis · disparador")
    win.attributes("-topmost", True)      # siempre encima de todo
    win.overrideredirect(True)
    win.geometry("200x250+300+200")       # compacta; redimensionable con el tirador
    win.minsize(150, 170)
    win.configure(bg=COL_BG)
    win._dx = win._dy = 0

    def _drag(widget):
        def start(e): win._dx, win._dy = e.x, e.y
        def move(e):
            win.geometry(f"+{win.winfo_pointerx()-win._dx}+{win.winfo_pointery()-win._dy}")
        widget.bind("<ButtonPress-1>", start)
        widget.bind("<B1-Motion>", move)

    # barra + cerrar
    barra = tk.Frame(win, bg="#242424", height=22)
    barra.pack(fill="x")
    tk.Label(barra, text="⚡ disparador", bg="#242424", fg="white",
             font=tkfont.Font(family="Segoe UI", size=9, weight="bold")).pack(side="left", padx=6)
    cerrar = tk.Label(barra, text="✕", bg="#242424", fg="#aaa", cursor="hand2",
                      font=tkfont.Font(family="Segoe UI", size=9, weight="bold"))
    cerrar.pack(side="right", padx=6)
    cerrar.bind("<Button-1>", lambda e: win.destroy())
    _drag(barra)

    # banner de modo
    banner = tk.Label(win, text=("● DINERO REAL" if es_real else "● PRÁCTICA (demo)"),
                      bg=COL_MODO, fg="white",
                      font=tkfont.Font(family="Segoe UI", size=10, weight="bold"))
    banner.pack(fill="x")

    # montos individuales
    montos_frame = tk.Frame(win, bg=COL_BG)
    montos_frame.pack(fill="x", padx=10, pady=(8, 4))
    tk.Label(montos_frame, text="monto por cuenta ($)", bg=COL_BG, fg="#999",
             font=tkfont.Font(family="Segoe UI", size=8)).pack(anchor="w")
    fila_m = tk.Frame(montos_frame, bg=COL_BG)
    fila_m.pack(fill="x", pady=2)
    tk.Label(fila_m, text="yo", bg=COL_BG, fg="#ccc",
             font=tkfont.Font(family="Segoe UI", size=9)).pack(side="left")
    e1 = tk.Entry(fila_m, width=6, justify="center")
    e1.insert(0, str(MONTO_1_DEFAULT)); e1.pack(side="left", padx=(4, 12))
    tk.Label(fila_m, text="primo", bg=COL_BG, fg="#ccc",
             font=tkfont.Font(family="Segoe UI", size=9)).pack(side="left")
    e2 = tk.Entry(fila_m, width=6, justify="center")
    e2.insert(0, str(MONTO_2_DEFAULT)); e2.pack(side="left", padx=4)

    def montos():
        def val(entry, defecto):
            try:
                v = float(entry.get()); return v if v > 0 else defecto
            except Exception:
                return defecto
        return [val(e1, MONTO_1_DEFAULT), val(e2, MONTO_2_DEFAULT)]

    # selector de activo (editable: se escribe o se despliega la lista)
    activo_frame = tk.Frame(win, bg=COL_BG)
    activo_frame.pack(fill="x", padx=10, pady=(4, 2))
    tk.Label(activo_frame, text="activo", bg=COL_BG, fg="#999",
             font=tkfont.Font(family="Segoe UI", size=8)).pack(anchor="w")
    valores = list(dict.fromkeys([ACTIVO] + ACTIVOS_COMUNES))  # el del .env primero, sin duplicar
    activo_var = tk.StringVar(value=ACTIVO)
    combo = ttk.Combobox(activo_frame, textvariable=activo_var, values=valores,
                         width=16, justify="center")
    combo.pack(fill="x", pady=1)

    def activo():
        v = activo_var.get().strip()
        return v if v else ACTIVO

    # estado / stats
    estado_lbl = tk.Label(win, text="listo", bg=COL_BG, fg="#888",
                          font=tkfont.Font(family="Segoe UI", size=8))
    estado_lbl.pack(pady=(2, 0))
    stats = {"w": 0, "l": 0, "e": 0, "pend": 0}
    stats_lbl = tk.Label(win, text="W0 · L0 · pend0", bg=COL_BG, fg="#aaa",
                         font=tkfont.Font(family="Consolas", size=9))
    stats_lbl.pack(pady=(0, 4))

    def notificar(msg):
        estado_lbl.config(text=msg)

    def confirmar_real():
        if MODO == "REAL" and CONFIRMAR_REAL:
            return messagebox.askyesno(
                "DINERO REAL",
                f"Vas a operar en REAL en 2 cuentas.\nActivo: {activo()}\nMontos: {montos()}\n¿Confirmás?")
        return True

    def click(accion):
        if not confirmar_real():
            return
        stats["pend"] += len(cuentas)
        _refrescar_stats()
        threading.Thread(
            target=disparar,
            args=(cuentas, accion, montos(), activo(), cola_resultados, notificar),
            daemon=True,
        ).start()

    def _refrescar_stats():
        total = stats["w"] + stats["l"]
        wr = f" · {stats['w']/total*100:.0f}%" if total else ""
        stats_lbl.config(text=f"W{stats['w']} · L{stats['l']} · pend{stats['pend']}{wr}")

    # BOTONES (escalan con el tamaño de la ventana)
    botones = tk.Frame(win, bg=COL_BG)
    botones.pack(fill="both", expand=True, padx=8, pady=(4, 6))
    bf = tkfont.Font(family="Segoe UI", size=12, weight="bold")
    tk.Button(botones, text="▲ COMPRA", bg=COL_CALL, fg="white", bd=0,
              activebackground="#00e676", font=bf, cursor="hand2",
              command=lambda: click("call")).pack(fill="both", expand=True, pady=(0, 4))
    tk.Button(botones, text="▼ VENTA", bg=COL_PUT, fg="white", bd=0,
              activebackground="#ff1744", font=bf, cursor="hand2",
              command=lambda: click("put")).pack(fill="both", expand=True, pady=(4, 0))

    # tirador de redimensionado (esquina inferior derecha)
    grip = tk.Label(win, text="◢", bg=COL_BG, fg="#666",
                    font=tkfont.Font(family="Segoe UI", size=10), cursor="sizing")
    grip.place(relx=1.0, rely=1.0, anchor="se")

    def _rz_start(e):
        win._rw, win._rh = win.winfo_width(), win.winfo_height()
        win._rx, win._ry = e.x_root, e.y_root

    def _rz_move(e):
        nw = max(150, win._rw + (e.x_root - win._rx))
        nh = max(170, win._rh + (e.y_root - win._ry))
        win.geometry(f"{nw}x{nh}")

    grip.bind("<ButtonPress-1>", _rz_start)
    grip.bind("<B1-Motion>", _rz_move)

    # drenaje de resultados (thread-safe) hacia las stats
    def drenar():
        try:
            while True:
                etq, r, gan = cola_resultados.get_nowait()
                stats["pend"] = max(0, stats["pend"] - 1)
                if r == "WIN": stats["w"] += 1
                elif r == "LOSS": stats["l"] += 1
                else: stats["e"] += 1
                _refrescar_stats()
        except queue.Empty:
            pass
        win.after(400, drenar)

    win.after(400, drenar)
    return win


# ==================================================================
def main():
    try:
        from dotenv import load_dotenv
    except ImportError:
        print("[ERROR] pip install python-dotenv")
        return
    load_dotenv()

    if MODO not in ("PRACTICE", "REAL"):
        print(f"[ERROR] MODO invalido: {MODO}")
        return
    if MODO == "REAL":
        print("\n*** ATENCION: MODO = REAL (dinero real, 2 cuentas) ***\n")

    _init_log()

    e1 = os.getenv("IQ_EMAIL"); p1 = os.getenv("IQ_PASSWORD")
    e2 = os.getenv("IQ_EMAIL_2"); p2 = os.getenv("IQ_PASSWORD_2")
    if not (e1 and p1):
        print("[ERROR] Falta cuenta 1 en .env (IQ_EMAIL, IQ_PASSWORD).")
        return
    if not (e2 and p2):
        print("[ERROR] Falta cuenta 2 en .env (IQ_EMAIL_2, IQ_PASSWORD_2).")
        return

    print(f"Conectando 2 cuentas en {MODO}...")
    iq1 = _conectar(e1, p1, "yo")
    iq2 = _conectar(e2, p2, "primo")
    cuentas = []
    if iq1: cuentas.append((iq1, "yo"))
    if iq2: cuentas.append((iq2, "primo"))
    if not cuentas:
        print("[ERROR] Ninguna cuenta conecto.")
        return
    if len(cuentas) == 1:
        print("[AVISO] Solo conecto una cuenta; operara solo esa.")

    cola = queue.Queue()
    win = construir_ventana(cuentas, cola)
    print(f"Disparador activo en {MODO}. Log -> {LOG_PATH}")
    win.mainloop()


if __name__ == "__main__":
    main()

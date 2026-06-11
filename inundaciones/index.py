import subprocess
import os
import sys
import time

BASE_DIR = os.path.expanduser('~/workspace/inundaciones')

def run_command(command, cwd):
    print(f"Ejecutando: {command} en {cwd}")
    # Usamos subprocess.Popen para que corra en segundo plano de forma independiente
    return subprocess.Popen(command, shell=True, cwd=cwd)

def main():
    processes = []
    while True:
        print("\n=== PANEL DE CONTROL - PROYECTO INUNDACIONES ===")
        print("1. Iniciar apis_handler.py (Sincronización NASA/Windy)")
        print("2. Iniciar core_ia.py (Uvicorn FastAPI)")
        print("3. Iniciar servidor Node.js (Dashboard Web)")
        print("4. Iniciar TODO el proyecto completo")
        print("5. Detener todos los procesos")
        print("6. Salir (dejar procesos corriendo)")

        opcion = input("Selecciona una opción (1-6): ")

        if opcion == '1':
            path = os.path.join(BASE_DIR, 'backend-python/app')
            p = run_command("python apis_handler.py", cwd=path)
            processes.append(p)
        elif opcion == '2':
            path = os.path.join(BASE_DIR, 'backend-python/app')
            p = run_command("uvicorn core_ia:app --host 0.0.0.0 --port 8000", cwd=path)
            processes.append(p)
        elif opcion == '3':
            path = os.path.join(BASE_DIR, 'web-node/src')
            p = run_command("node server.js", cwd=path)
            processes.append(p)
        elif opcion == '4':
            path_py = os.path.join(BASE_DIR, 'backend-python/app')
            path_node = os.path.join(BASE_DIR, 'web-node/src')

            p1 = run_command("python apis_handler.py", cwd=path_py)
            p2 = run_command("uvicorn core_ia:app --host 0.0.0.0 --port 8000", cwd=path_py)
            p3 = run_command("node server.js", cwd=path_node)

            processes.extend([p1, p2, p3])
            print("¡Todos los módulos iniciados!")
        elif opcion == '5':
            print("Deteniendo procesos...")
            for p in processes:
                p.terminate()
            processes = []
        elif opcion == '6':
            print("Saliendo del menú... (los procesos en segundo plano siguen activos).")
            sys.exit(0)
        else:
            print("Opción no válida, elige del 1 al 6.")

if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print("\nSaliendo...")

import subprocess
import sys
import os
import signal
import time

# ==========================================
# LIFELINK PROCESS MANAGER
# ==========================================

BASE_DIR = os.path.dirname(
    os.path.abspath(__file__)
)

PYTHON = sys.executable

processes = []


def start_process(name, module=None, script=None):

    if module:
        command = [
            PYTHON,
            "-u",
            "-m",
            module
        ]

    elif script:
        command = [
            PYTHON,
            "-u",
            script
        ]

    else:
        raise ValueError("Module or script required")

    print(f"[STARTING] {name}", flush=True)

    process = subprocess.Popen(
        command,
        cwd=BASE_DIR
    )

    processes.append((name, process))

    print(
        f"[RUNNING] {name} | PID: {process.pid}",
        flush=True
    )


def stop_all():

    print("\nStopping LifeLink services...")

    for name, process in processes:
        if process.poll() is None:

            print(f"Stopping {name}...")

            process.terminate()

    for name, process in processes:
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()

    print("All LifeLink services stopped.")


def main():

    try:

        print("=" * 50)
        print("       LIFELINK SYSTEM STARTING")
        print("=" * 50)

        # 1. Blood Bank Timeout Worker
        start_process(
            "Blood Bank Timeout Worker",
            module="app.ai_ml.assignment_timeout"
        )

        # 2. Donor Zone Scheduler
        start_process(
            "Donor Zone Scheduler",
            module="app.ai_ml.zone_scheduler_runner"
        )

        # 3. Flask Web Application
        start_process(
            "LifeLink Flask Server",
            script="run.py"
        )
        # 3. Automatic Donor Status Worker
        start_process(
            "Automatic Donor Status Worker",
            module="app.ai_ml.donor_status_runner"
        )
    

        print("\n" + "=" * 50)
        print("ALL LIFELINK SERVICES STARTED")
        print("=" * 50)

        print("\nPress CTRL+C to stop all services.\n")

        while True:

            for name, process in processes:

                exit_code = process.poll()

                if exit_code is not None:
                    print(
                        f"\n[ERROR] {name} stopped "
                        f"with exit code {exit_code}"
                    )
                    return

            time.sleep(2)

    except KeyboardInterrupt:
        print("\nShutdown requested.")

    finally:
        stop_all()


if __name__ == "__main__":
    main()

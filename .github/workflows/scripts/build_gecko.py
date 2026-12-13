import os
import signal
import subprocess
import sys
import time

JOB_TIME_LIMIT = 360 * 60
CHECKPOINT_TIME = 45 * 60
SHUTDOWN_GRACE = 120

def build_command():
    if os.environ["GECKO_RESUME"] == "true":
        return ["./engine/firefox/mach", "build"]

    command = ["./tools/development/build-gecko.sh"]
    if os.environ["GECKO_VARIANT"] == "nojemalloc":
        command.append("--disable-jemalloc")
    command.extend(["--use-sccache", "--auto-clobber"])
    if os.environ.get("GECKO_DISABLE_LTO") == "true":
        command.append("--disable-lto")
    return command

def process_group_running(pgid):
    # Darwin may return EPERM for killpg(pgid, 0) after the group exits.
    # Inspect members instead, ignoring zombies that cannot write build files.
    processes = subprocess.check_output(["ps", "-axo", "pgid=,stat="], text=True)
    for line in processes.splitlines():
        group, state = line.split()
        if int(group) == pgid and not state.startswith("Z"):
            return True
    return False


def stop(build):
    try:
        os.killpg(build.pid, signal.SIGTERM)
    except ProcessLookupError:
        build.poll()
        return
    except PermissionError:
        if process_group_running(build.pid):
            raise
        build.poll()
        return

    deadline = time.monotonic() + SHUTDOWN_GRACE
    while time.monotonic() < deadline:
        build.poll()
        if not process_group_running(build.pid):
            return
        time.sleep(1)

    try:
        os.killpg(build.pid, signal.SIGKILL)
    except ProcessLookupError:
        build.poll()
        return
    except PermissionError:
        if process_group_running(build.pid):
            raise
        build.poll()
        return
    sys.exit("Gecko build did not stop in time to save a checkpoint.")

def main():
    build = subprocess.Popen(build_command(), start_new_session=True)

    if os.environ["GECKO_FINAL_STAGE"] == "true":
        return build.wait()

    deadline = int(os.environ["JOB_STARTED"]) + JOB_TIME_LIMIT - CHECKPOINT_TIME
    try:
        return build.wait(timeout=deadline - time.time())
    except subprocess.TimeoutExpired:
        stop(build)

    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        output.write("timed_out=true\n")
    return 0

if __name__ == "__main__":
    sys.exit(main())

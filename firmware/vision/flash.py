"""비전 모듈(ESP32-S3)에 펌웨어를 굽는다 (PC·Pi 같음, 빌드 도구 없이).

  python firmware/vision/flash.py [포트]                    저장소의 patrol_cam.bin을 구움
  python firmware/vision/flash.py [포트] --bin 파일.bin     다른 펌웨어 (Hiwonder 공장 펌웨어 등)

포트를 안 주면 .env의 VISION_PORT, 그것도 없으면 알아서 찾음 (edge/ports.py).

비전 모듈 USB-C를 PC나 Pi에 직접 꽂고 굽는다 (MechDog 보드를 거쳐서는 못 구움, 둘 사이는 I2C 숫자 통로).
설정은 Hiwonder 안내와 같다: ESP32-S3, 주소 0x0, 460800, 80MHz, DIO.
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def main(args):
    import argparse

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port", nargs="?")
    ap.add_argument("--bin", default=str(Path(__file__).with_name("patrol_cam.bin")))
    a = ap.parse_args(args)
    sys.path.insert(0, str(ROOT))
    from edge import config  # .env를 읽음

    bin_path = Path(a.bin)
    from edge import ports

    port = a.port or ports.resolve(config.VISION_PORT, "vision")
    dog = ports.resolve(config.DOG_PORT, "dog")
    if not bin_path.is_file():
        sys.exit("펌웨어 파일이 없습니다: %s" % bin_path)
    if not port:
        sys.exit("비전 모듈 포트를 못 찾음. 모듈 USB를 꽂거나 포트를 주세요 (찾기: python -m edge.hwcheck ports)")
    # 같은 CH340 칩이라 포트를 헷갈리기 쉽다. MechDog 보드에 굽기를 시도하면 보드가 재시작돼 로봇이 주저앉음
    if dog and os.path.realpath(port) == os.path.realpath(dog):
        sys.exit("%s는 MechDog 보드 포트입니다. 비전 모듈 포트를 확인하세요" % port)
    cmd = [sys.executable, "-m", "esptool", "--chip", "esp32s3", "--port", port, "--baud", "460800",
           "write_flash", "--flash_mode", "dio", "--flash_freq", "80m", "0x0", str(bin_path)]
    print("굽기:", bin_path.name, "→", port)
    try:
        return subprocess.run(cmd).returncode
    except FileNotFoundError:
        sys.exit("esptool이 없습니다: pip install esptool")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

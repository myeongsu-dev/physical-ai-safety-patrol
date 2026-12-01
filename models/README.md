# models

학습한 모델 파일은 용량이 커서 저장소에 올리지 않고 구글 드라이브에서 받습니다.

- 받는 곳: https://drive.google.com/drive/folders/11DNwTFfCMB1T5SMDzss-aLR3bMwubF-x
- 클래스 순서: `0 fire`, `1 head`, `2 helmet`, `3 person`

## 넣는 법

드라이브의 `safety/` 아래 버전 폴더 하나를 받아 여기 `models/safety/`에 그대로 넣습니다.

```
models/safety/helmet_fire_v5_26n/
├── best.pt
├── best_320_ncnn_model/
└── best_640_ncnn_model/
```

`edge/detect.py`는 버전 폴더 중 이름순 마지막 것을 고르고, 그 안에서 `*_ncnn_model` > `*.onnx` > `*.pt` 순서로 찾습니다. ncnn 폴더가 둘이면 이름순 첫 번째(`best_320_ncnn_model`)를 씁니다. 기본 입력 크기(`DETECT_IMGSZ`)는 320입니다.

## 버전

| 버전 | 기반 모델 | mAP50 | mAP50-95 | 파일 |
|---|---|---|---|---|
| helmet_fire_v5_26n | yolo26n | 0.867 | 0.566 | pt, ncnn 320, ncnn 640 |
| helmet_fire_v4_26n | yolo26n | 0.865 | 0.564 | pt, onnx, ncnn |
| helmet_fire_v4_8n | yolov8n | 0.858 | 0.559 | pt, onnx, ncnn |
| helmet_fire_v4_11n | yolo11n | 0.858 | 0.555 | pt, onnx, ncnn |

v4 세 개는 같은 검증 데이터로 쟀고, v5는 검증 데이터가 달라 숫자를 그대로 비교할 수 없습니다. 드라이브의 `이전/`에는 기록용 모델(`helmet_fire_v1~v3`, 불꽃만 찾는 `fire_v1~v3`)이 있습니다.

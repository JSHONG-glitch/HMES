# PVF – 휴대폰 삭제 영상 포렌식 (Phone Video Forensics)

삼성 갤럭시 등 Android 휴대폰을 **USB 케이블로 PC에 연결**해 삭제된 영상의 흔적을 수집하고,
SD카드·디스크 이미지의 비할당 영역에서 영상 파일을 **카빙(복구)** 하는 도구입니다.
원본 저장장치는 **읽기 전용**으로만 다루고, 수집한 모든 파일의 SHA-256/MD5 해시와 작업 이력(감사 로그)을 기록합니다.

> ⚠️ 본인 소유이거나 적법한 권한(동의·영장 등)이 있는 기기에만 사용하세요.

## 무엇을 복구/확인할 수 있나

| 대상 | 방법 | 루트 | 비고 |
|---|---|---|---|
| 갤러리·내 파일 **휴지통**에 있는 영상 (`.trashed-*`, 30일 보관) | ② 삭제 흔적 수집 | 불필요 | Android 11+ (One UI 3+) **가장 가능성 높음** |
| 제조사/앱 **휴지통 폴더** (삼성 갤러리 `.Trash`, MIUI `.trashBin` 등) | ② 삭제 흔적 수집 | 불필요 | Android 11+ 에서는 앱 전용 폴더 접근이 제한될 수 있음 |
| SD카드 `LOST.DIR`/`FOUND.000`, 숨김 폴더(`.nomedia`) 영상 | ② / 폴더 스캔 | 불필요 | |
| MediaStore **휴지통 레코드**, 파일이 없는 레코드, **고아 썸네일** | ② 삭제 흔적 수집 | 불필요 | 삭제 사실·파일명·시각의 증거 |
| **microSD 카드**에서 완전 삭제된 영상 | ③ 카빙 (카드 리더로 PC 연결) | 불필요 | FAT32/exFAT 비암호화 → 덮어쓰이지 않은 영상 복구 가능 |
| 디스크 이미지(.img/.dd) 안의 삭제 영상 | ③ 카빙 | – | 다른 도구로 만든 이미지도 가능 |
| 내부 저장소 비할당 영역 | ④ 파티션 덤프 → 카빙 | **필요** | 삼성은 FBE 암호화 + 루팅 시 Knox 초기화 → **사실상 불가** |
| MediaStore DB(`external.db`) 삭제 레코드 흔적 | ② (루트일 때 자동) | 필요 | |
| 아이폰 '최근 삭제된 항목' 영상 | ⑤ iOS 백업 | – | iTunes/Finder 비암호화 백업 |

지원 영상 포맷(카빙): MP4 / MOV / 3GP / M4V (ISO BMFF), AVI, MKV / WebM, FLV, WMV / ASF.
ISO BMFF 파일은 생성 시각, 길이, 해상도, 코덱, GPS(`©xyz`), 촬영 기기(`com.android.model` 등) 메타데이터도 추출합니다.

## 설치 (Windows 기준)

1. **Python 3.9 이상** 설치 – https://www.python.org/downloads/ ("Add python.exe to PATH" 체크, tcl/tk 포함 기본값)
2. **ADB(Android platform-tools)** – https://developer.android.com/tools/releases/platform-tools
   압축을 풀어 나온 `platform-tools` 폴더를 이 프로그램 폴더 안에 넣거나(자동 인식), 원하는 위치에 두고 GUI ① 탭에서 `adb.exe` 경로를 지정
3. **삼성 USB 드라이버** – Smart Switch PC 버전을 설치하면 함께 설치됩니다 (기기가 인식되지 않을 때만 필요)
4. (선택) **ffmpeg** – 복구 파일의 재생 가능 여부 검증·썸네일 생성용. `ffmpeg.exe`/`ffprobe.exe` 를 프로그램 폴더 또는 PATH 에 두면 자동 인식
   (`pip install imageio-ffmpeg` 로 ffmpeg 만 자동 설치할 수도 있습니다)

추가 파이썬 패키지는 필요 없습니다(표준 라이브러리만 사용).

```bat
:: 프로그램 폴더에서
run_gui.bat            :: 그래픽 화면
python -m pvf --help   :: 명령줄
```

## 휴대폰 준비 (삼성 갤럭시)

1. 설정 → 휴대전화 정보 → 소프트웨어 정보 → **빌드 번호 7회 탭** → 개발자 옵션 활성화
2. 설정 → 개발자 옵션 → **USB 디버깅** 켜기
3. USB 케이블로 PC 연결 → 휴대폰의 "USB 디버깅을 허용하시겠습니까?" 에서 **허용**
4. 프로그램 ① 탭 → [기기 검색] → 상태 "연결됨" 확인

> 삼성 기기는 부트로더 언락/루팅 시 Knox 가 작동해 **기기가 초기화(모든 데이터 삭제)** 됩니다.
> 복구 대상 휴대폰에서는 절대 루팅을 시도하지 마세요. 루트 없이 가능한 ②·③ 방법을 먼저 사용하세요.

## 사용 순서 (GUI)

1. 상단에서 **사건 폴더**(결과 저장 위치)와 조사자 이름을 입력 → [사건 열기/생성]
2. **① 휴대폰 연결** – [기기 검색] → [기기 정보 확인] (모델·Android 버전·암호화 상태 기록)
3. **② 삭제 흔적 수집** – [수집 시작] : 휴지통/앱 휴지통/썸네일 수집 + MediaStore 분석 → 자동 보고서
4. (microSD 가 있으면) 카드를 빼서 카드 리더로 PC 에 연결 → **③ 카빙** → [물리 디스크(SD카드)...] 에서 카드 선택 → [카빙 시작]
   - Windows 에서 물리 디스크를 읽으려면 **관리자 권한**으로 실행 (`run_gui.bat` 우클릭 → 관리자 권한으로 실행)
   - 카드가 드라이브 문자(E: 등)로 보이면 `\\.\E:` 를 직접 입력해도 됩니다
5. **⑥ 결과/보고서** – 항목 확인, [보고서 생성] → `report.html` (CSV/JSON 동시 생성)

## 명령줄 예시

```bat
python -m pvf devices                                     :: 연결된 기기
python -m pvf auto --case D:\cases\case001 --verify      :: [권장] 루트 없이 가능한 수집·분석 전체
python -m pvf logical --case D:\cases\case001            :: 삭제 흔적 수집만
python -m pvf disks                                       :: PC 의 물리 디스크 (SD카드 리더 확인)
python -m pvf carve \\.\PhysicalDrive2 --case D:\cases\case001 --verify   :: SD카드 카빙 (관리자 권한)
python -m pvf carve sdcard.img --case D:\cases\case001 --formats mp4,avi --thorough
python -m pvf scan-folder E:\ --case D:\cases\case001    :: 드라이브로 마운트된 SD카드의 휴지통/LOST.DIR 스캔
python -m pvf partitions                                  :: (루트) 파티션 목록
python -m pvf image --partition mmcblk1 --case D:\cases\case001 --carve   :: (루트) SD카드 파티션 덤프 후 카빙
python -m pvf ios-backup --list                           :: iTunes 백업 목록
python -m pvf ios-backup "C:\Users\me\Apple\MobileSync\Backup\<UDID>" --case D:\cases\iphone
python -m pvf report --case D:\cases\case001 --verify    :: 보고서 재생성 (+ffprobe 검증)
```

## 사건 폴더 구조

```
case001/
├─ case.json      사건·기기·소스·항목 전체 기록 (JSON)
├─ audit.log      모든 작업의 시각별 감사 로그 (chain of custody)
├─ logical/       휴대폰에서 복사한 휴지통/숨김 영상 (원본 폴더 구조 유지, 휴지통 파일은 원래 이름으로 복원)
├─ carved/        카빙으로 복구한 파일  carved_00001_0x<오프셋>[_partial].<확장자>
├─ images/        파티션 덤프 이미지 (+ .sha256)
├─ db/            추출한 external.db (+ -wal)
├─ ios/           iOS 백업에서 추출한 영상
├─ thumbnails/    보고서용 썸네일 (ffmpeg 있을 때)
└─ report.html / report.csv / report.json
```

카빙 결과의 상태
- **완전**: 컨테이너 구조가 온전함 (ISO BMFF 는 ftyp+moov+mdat 확인)
- **부분(손상)**: `moov`(인덱스) 없음 = 덮어쓰기/미완성 파일. 같은 휴대폰의 정상 영상을 참조하는 복구 도구(untrunc 등)로 수리 가능할 수 있음.
  소스 끝에서 잘림, 녹화 중단(mdat 크기 0) 등도 부분으로 표시

## 한계와 주의

- 최신 Android 내부 저장소는 파일 기반 암호화(FBE)이며 삭제 즉시 TRIM/discard 가 이루어지는 경우가 많아,
  루트 권한이 있어도 내부 저장소 카빙은 대부분 결과가 없습니다. 휴지통(30일)·SD카드·클라우드 휴지통이 현실적인 경로입니다.
- Android 11 이상에서는 `Android/data/<앱>` 폴더가 ADB 에서 보이지 않을 수 있습니다(해당 버전은 휴지통이 `.trashed-*` 방식이므로 영향이 적음).
- 삼성 클라우드 / Google 포토 휴지통은 웹에서 확인하세요. 보안 폴더(Secure Folder) 안의 영상은 별도 사용자 영역이라 루트 없이는 접근할 수 없습니다.
- 카빙은 파일시스템 메타데이터가 아닌 내용 시그니처에 의존하므로 원래 파일명·경로는 알 수 없습니다(메타데이터의 촬영 시각·기기 정보로 보완).

## 개발/테스트

```bash
pip install -r requirements-dev.txt
pytest -q               # ffmpeg 가 있으면 실제 인코더 샘플까지 검증
```

단일 실행 파일(.exe) 빌드: `build_exe.bat` (PyInstaller)

## 라이선스

MIT

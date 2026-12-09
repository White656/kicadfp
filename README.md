# kicadfp

Библиотека и редактор файлов посадочных мест KiCad (`.kicad_mod`, библиотеки `.pretty`)
на языке Python. Этап 1: работа с корпусами компонентов.

* чтение и запись файлов KiCad 6, 7, 8, 9 (и 10-dev) **без потерь** — неизвестные узлы,
  атрибуты и порядок сохраняются; файлы, записанные KiCad 8+, воспроизводятся байт в байт;
* объектная модель `Footprint` / `Pad` / `Line` / `Rect` / `Circle` / `Arc` / `Poly` /
  `Text` / `Model` как представления над деревом S-выражений;
* проверка корректности (`validate`), генераторы типовых корпусов (DIP, штыревые разъёмы,
  резисторы, конденсаторы, диоды, транзисторы, корпуса лабораторных работ);
* интерфейс командной строки `kicadfp` и графический интерфейс на PySide6;
* чтение и преобразование библиотек старого формата `.mod` (PCBNEW-LibModule-V1).

Ядро не имеет зависимостей, кроме стандартной библиотеки Python ≥ 3.10.

## Установка

```bash
pip install .            # ядро, API и CLI
pip install ".[gui]"     # + графический интерфейс (PySide6)
pip install ".[dev]"     # + тесты
```

### С нуля на чистой машине (macOS / Linux)

Одной командой (macOS / Linux: сама поставит Python 3.12 и PySide6 через uv, исходники — в `~/kicadfp`, ярлык `kicadfp.command` на рабочем столе):

```bash
curl -fsSL https://raw.githubusercontent.com/White656/kicadfp/main/install.sh | bash
```

Вручную — нужны Python ≥ 3.10 и git. Системный `python3` в macOS (3.9) не подходит.

```bash
# macOS (Homebrew)
brew install python@3.12 git
# Ubuntu / Debian: Python, venv и библиотеки, без которых не стартует Qt
sudo apt install -y python3 python3-venv python3-pip git libxcb-cursor0 libegl1 libgl1 libxkbcommon-x11-0

git clone https://github.com/White656/kicadfp.git
cd kicadfp
python3 -m venv .venv            # на macOS: python3.12 -m venv .venv
source .venv/bin/activate
pip install -U pip
pip install ".[gui]"

kicadfp gui                      # единое окно: корпуса и платы
kicadfp board плата.brd          # сразу открыть плату
kicadfp place плата.brd --rule nets --first-by size --first-at center \
    --weights pads --workers 4 --edge 2 --spacing 2 --optimize local -o out.brd
```

Следующие запуски: `cd kicadfp && source .venv/bin/activate && kicadfp gui`.
Проверка установки: `pip install ".[dev]" && python -m pytest -q`.

## Быстрый старт

```python
import kicadfp

fp = kicadfp.load("Package_DIP.pretty/DIP-14_W7.62mm.kicad_mod")
for pad in fp.pads:
    pad.size_x = pad.size_y = 1.3
    pad.drill.diameter = 0.8
fp.pad("1").shape = "rect"
fp.name = "dip14"
for issue in fp.validate():
    print(issue.level, issue.code, issue.message)
lib = kicadfp.Library("br8_timer.pretty", create=True)
lib.add(fp)
lib.save_all()
```

```bash
kicadfp info dip14.kicad_mod
kicadfp pads dip14.kicad_mod
kicadfp set dip14.kicad_mod "pad[*].drill" 0.8 --write
kicadfp validate br8_timer.pretty --strict
kicadfp gen dip --pins 14 --pitch 2.5 --row-pitch 7.5 -o br8_timer.pretty/dip14.kicad_mod
kicadfp fmt br8_timer.pretty --write
kicadfp convert old_lib.mod -o old_lib.pretty
kicadfp gui
```

Документация: `docs/` (описание программы, руководство пользователя, руководство
программиста, программа и методика испытаний).

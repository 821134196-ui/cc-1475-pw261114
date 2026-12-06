"""支持 ``python3 -m dns_lab ...`` 运行。"""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())

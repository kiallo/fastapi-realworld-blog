"""统一的 JSON 响应类。

Starlette 的 JSONResponse 只声明 media_type="application/json"，
而它只在 media_type 以 text/ 开头时才补 charset。
结果：Windows PowerShell 5.1 的 Invoke-RestMethod 拿不到 charset，
按 Latin-1 解码，中文全变 `çè®º`（浏览器不受影响，因为默认按 UTF-8 解）。

这里显式写上 charset，让所有客户端都能正确解码。
"""

from fastapi.responses import JSONResponse


class UTF8JSONResponse(JSONResponse):
    media_type = "application/json; charset=utf-8"

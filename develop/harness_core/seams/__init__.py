"""能力接縫：可替換的能力。

每個子目錄是一個**完整的接縫**——Service Definition、Service Provider、Consumer
三個角色放在一起。三角色齊全才算接縫；放在一起，少一個一眼看得出來。

``seams`` 可以 import ``core``，但 ``core`` 不 import ``seams``。
"""

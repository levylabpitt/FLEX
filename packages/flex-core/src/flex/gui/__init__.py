"""What FLEX's app windows share: the look (:mod:`flex.gui.theme`), common widgets
(:mod:`flex.gui.widgets`) and the worker thread that talks to the instrument
(:mod:`flex.gui.worker`). Needs the ``[gui]`` extra: ``pip install flex-core[gui]``.
"""

import PySide6.QtCore  # noqa: F401 - before pyqtgraph, which would take PyQt6 if the PC has it

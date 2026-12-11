"""edge-intelligence: the analytical engine of the edge fleet ecosystem.

It reads an EdgeShell database (read only: the data lake replica), finds what
is going wrong or about to, asks a local decision model for a second opinion,
and has a small local language model write the report. Nothing leaves the
server, nothing on the nodes is touched, and every flag carries its numbers.
"""
__version__ = '0.1.1'

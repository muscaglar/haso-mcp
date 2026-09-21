"""The vocabulary of the house: frozen dataclasses, enums and identifier types, and nothing else.

Every value that crosses a layer boundary is defined here, so a reader can learn the whole
system's nouns from one package. Nothing in it performs I/O, reads a clock or imports another
layer. Names are imported from the module that defines them (`haso_house.domain.entities`), never
from this package, so that each file can be read and changed on its own.
"""

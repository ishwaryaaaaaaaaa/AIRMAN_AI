"""Answer key for tests: the same brute-force search the server uses.

It relies on rules.validate, so it finds the best plan under the checker but
does not prove the checker itself is right.
"""

from skynet.optimality import all_valid_plans

__all__ = ["all_valid_plans"]

# Tests hôte du firmware (modules portables uniquement, sans ESP-IDF).
#
#   make test      compile et exécute tous les programmes de test
#   make clean
#
# Chaque fichier firmware/tests/*.c et firmware/*/host/*.c devient un
# programme autonome, lié avec les modules portables :
#   - firmware/common/*.c        (trame TSP1)
#   - firmware/*/core/*.c        (logique métier sans dépendance IDF)

# Les chemins sont résolus depuis ce Makefile (et non depuis le répertoire
# courant) : `make -C firmware test` et `make -f firmware/Makefile test`
# fonctionnent tous les deux.
ROOT := $(patsubst %/,%,$(dir $(lastword $(MAKEFILE_LIST))))

CC ?= cc
CFLAGS ?= -std=c11 -O2 -Wall -Wextra -Werror -g
INCLUDES = -I$(ROOT)/common -I$(ROOT)/motor/core -I$(ROOT)/web/core
SANITIZE ?= -fsanitize=address,undefined -fno-omit-frame-pointer

TEST_SRCS := $(wildcard $(ROOT)/tests/*.c) $(wildcard $(ROOT)/*/host/*.c)
CORE_SRCS := $(wildcard $(ROOT)/common/*.c) $(wildcard $(ROOT)/*/core/*.c)
TEST_BINS := $(patsubst $(ROOT)/%.c,$(ROOT)/build/%,$(TEST_SRCS))

all: test

$(ROOT)/build:
	@mkdir -p $(ROOT)/build

$(ROOT)/build/%: $(ROOT)/%.c $(CORE_SRCS) | $(ROOT)/build
	@mkdir -p $(dir $@)
	$(CC) $(CFLAGS) $(SANITIZE) $(INCLUDES) -o $@ $< $(CORE_SRCS) -lm

test: $(TEST_BINS)
	@status=0; for t in $(TEST_BINS); do \
		echo "== $$t"; ./$$t || status=1; \
	done; exit $$status

clean:
	rm -rf $(ROOT)/build

.PHONY: all test clean

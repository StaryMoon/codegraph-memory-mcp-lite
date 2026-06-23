from pkg.trainer import Trainer


def evaluate():
    trainer = Trainer()
    return trainer.train_step("sample")


if __name__ == "__main__":
    print(evaluate())

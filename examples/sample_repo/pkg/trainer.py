from pkg.model import TinyRestorationModel


class Trainer:
    def __init__(self):
        self.model = TinyRestorationModel()

    def train_step(self, batch):
        return self.model.forward(batch)

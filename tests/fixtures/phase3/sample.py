def eligible(score, verified):
    if verified is not True:
        return False
    if type(score) is not int:
        return False
    return 60 <= score < 100

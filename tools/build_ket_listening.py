#!/usr/bin/env python3
"""KET 听力题库（30 段，按 A2 Key 听力真实题型仿写，A2 词汇，四年级友好）。

题型（与官方一致）：
  Part 1  短对话，三选一
  Part 2  独白，笔记填空
  Part 3  对话，三选一
  Part 4  独白，笔记填空
  Part 5  对话，信息填空（含按字母拼写的名字、数字）

题目全部是仿写，不取自官方真题。录音由 tts_ket_listening.py 合成。

字段：
  script     [[说话人, 台词], ...]   N=旁白 M=男声 F=女声。每段材料读两遍。
  questions  q 题干；answer 标准答案；options 三个选项（顺序每次打开都会打乱）；
             heard 答案在录音里的原话（用于自动核对：答案必须真的在录音里出现过）
  kind       choice 选择题 / gap 填空题（起步阶段 gap 也以选择题形式出现）
  say        选择题由旁白读出的题干（省略则读 q）

写完运行本脚本：python3 build_ket_listening.py [--dry-run]   —— 自检通过才会写入 items.json。
"""
import json, os, re, sys

OUT = "/Users/ym/apps/study-portal/data/listening/items.json"


def norm(s: str) -> str:
    s = (s or "").lower().replace("—", " ").replace("’", "'")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z'0-9 ]", " ", s)).strip()


def say_choice(intro: str, lines: list, questions: list, end: str) -> list:
    """对话 + 选择题：材料 → 旁白读题 → 材料再读一遍。"""
    qs = [("N", q.get("say") or q["q"]) for q in questions]
    script = ([("N", intro)] + lines + [("N", "Now listen and answer the questions.")] + qs
              + [("N", "You will hear the recording again.")] + lines + [("N", end)])
    return script, questions          # 选择题：题目列表随台词一起交给 item()


def say_mono(intro: str, lines: list, again: str, end: str) -> list:
    """独白 / 对话 + 填空：材料 → 旁白提示 → 材料再读一遍。"""
    return [("N", intro)] + lines + [("N", again)] + lines + [("N", end)]


def mc(q, answer, a2, a3, heard):
    return {"q": q, "kind": "choice", "answer": answer, "options": [answer, a2, a3], "heard": heard}


def gap(q, answer, d1, d2, heard):
    return {"q": q, "kind": "gap", "answer": str(answer), "options": [str(answer), str(d1), str(d2)],
            "heard": heard}


ITEMS = []


def item(id_, part, title, brief, script, questions=None):
    if isinstance(script, tuple):     # say_choice 返回 (台词, 题目)
        script, questions = script
    ITEMS.append({"id": id_, "part": part, "title": title, "brief": brief, "script": script,
                  "questions": questions})


# ───────────────────────────── Part 1：短对话，三选一
item("ket-l01", 1, "Phone call to Grandma", "听一段电话对话，选出正确答案。", say_choice(
     "You will hear a boy calling his grandma.", [
         ("M", "Hello, Grandma! This is Danny."),
         ("F", "Oh, hello Danny! How are you?"),
         ("M", "I'm fine, thanks. Grandma, can you come to my school on Friday? We have our Sports Day."),
         ("F", "I'd love to, but Friday is difficult. What about Saturday?"),
         ("M", "Saturday is great! It starts at nine o'clock in the morning, on the school playground."),
     ], [
         mc("Which day will Grandma come to school?", "Saturday", "Friday", "Sunday", ["what about saturday"]),
         mc("What time does the Sports Day start?", "9 o'clock", "8 o'clock", "10 o'clock",
            ["it starts at nine o'clock"]),
         mc("Where is the Sports Day?", "On the school playground", "In the classroom", "In the park",
            ["on the school playground"]),
     ], "That is the end of Part 1."))

item("ket-l02", 1, "At the library", "听两个朋友的对话，选出正确答案。", say_choice(
     "You will hear a girl talking to her friend about the school library.", [
         ("M", "The library is closed today, you know."),
         ("F", "Closed? Why? It's Wednesday!"),
         ("M", "There's a big clean today. But we can go tomorrow after class."),
         ("F", "OK. I want to borrow a book about animals. Can I keep it for two weeks?"),
         ("M", "Yes, two weeks. But don't forget: no food or drinks inside."),
     ], [
         mc("Why is the library closed today?", "Because of a big clean", "Because it's Sunday",
            "Because of a test", ["there's a big clean today"]),
         mc("When can the girl go to the library?", "Tomorrow", "Today", "Next week", ["we can go tomorrow"]),
         mc("How long can she keep the book?", "Two weeks", "One week", "Three weeks", ["yes two weeks"]),
     ], "That is the end of Part 1."))

item("ket-l06", 1, "Birthday present", "听一段对话，选出正确答案。", say_choice(
     "You will hear a girl and her dad planning a present for Mum.", [
         ("F", "Dad, Mum's birthday is next Monday. What present can we buy her?"),
         ("M", "Good idea! She loves reading. Let's get her a book from the bookshop."),
         ("F", "But she has many books already. How about some flowers?"),
         ("M", "Hmm, flowers are nice, but they die quickly. Let's do both! A book and flowers. "
               "And you can make a birthday card at school."),
         ("F", "Great. We can buy them on Saturday. Mum doesn't know anything!"),
     ], [
         mc("When is Mum's birthday?", "Monday", "Saturday", "Sunday", ["mum's birthday is next monday"]),
         mc("What did Dad want first?", "A book", "Flowers", "A card",
            ["let's get her a book from the bookshop"]),
         mc("When will they buy the presents?", "Saturday", "Monday", "Friday", ["we can buy them on saturday"]),
     ], "That is the end of Part 1."))

item("ket-l07", 1, "The school trip", "听两个同学的对话，选出正确答案。", say_choice(
     "You will hear two children talking about a school trip.", [
         ("M", "Are you coming on the school trip to the museum next week?"),
         ("F", "Yes! Which day is it?"),
         ("M", "It's on Wednesday. The bus leaves at ten o'clock, so we must be at school by nine."),
         ("F", "Ten o'clock? I thought it was at nine. OK. How much does it cost?"),
         ("M", "It's five pounds. Please bring the money to Mr Brown tomorrow."),
         ("F", "Five pounds. Great. What should I bring?"),
         ("M", "A pencil and your notebook. And please don't bring any food. We'll eat at the museum café."),
     ], [
         mc("Which day is the school trip?", "Wednesday", "Thursday", "Tuesday", ["it's on wednesday"]),
         mc("What time does the bus leave?", "10 o'clock", "9 o'clock", "11 o'clock",
            ["the bus leaves at ten o'clock"]),
         mc("How much does the trip cost?", "5 pounds", "4 pounds", "6 pounds", ["it's five pounds"]),
         mc("Who will the children give the money to?", "Mr Brown", "Mr Green", "Miss Taylor",
            ["bring the money to mr brown"]),
     ], "That is the end of Part 1."))

item("ket-l08", 1, "At the pet shop", "听一段对话，选出正确答案。", say_choice(
     "You will hear a boy and his mum talking in a pet shop.", [
         ("M", "Mum, look at these fish! Can we take some home?"),
         ("F", "Hmm. How many do you want?"),
         ("M", "Three. They're only two pounds each."),
         ("F", "OK. But you must feed them every day."),
         ("M", "I promise. What about that big fish?"),
         ("F", "That one is too big for our tank. Let's take the small orange ones."),
         ("M", "OK. And can we get a cat next year?"),
         ("F", "Let's talk about that next year!"),
     ], [
         mc("How many fish does the boy want?", "Three", "Two", "Four", ["three they're only two pounds each"]),
         mc("How much is each fish?", "2 pounds", "1 pound", "3 pounds", ["they're only two pounds each"]),
         mc("What must the boy do every day?", "Feed the fish", "Clean the tank", "Play with the fish",
            ["you must feed them every day"]),
         mc("Which fish will they take?", "The small orange ones", "The big one", "The small black ones",
            ["let's take the small orange ones"]),
     ], "That is the end of Part 1."))

item("ket-l09", 1, "Weekend plans", "听两个朋友的电话对话，选出正确答案。", say_choice(
     "You will hear two friends talking on the phone.", [
         ("F", "Do you want to play football on Saturday morning?"),
         ("M", "Sorry, I can't. I'm going to my grandpa's house on Saturday morning. But I'm free in the afternoon."),
         ("F", "Great. Let's play at two o'clock in the park."),
         ("M", "Two o'clock is OK. Is Ben coming too?"),
         ("F", "No, Ben is ill. But Kim can come."),
         ("M", "Oh no, I hope Ben is better soon. OK, see you at two."),
     ], [
         mc("Where is the boy going on Saturday morning?", "His grandpa's house", "The park", "Ben's house",
            ["i'm going to my grandpa's house on saturday morning"]),
         mc("What time will they play football?", "2 o'clock", "12 o'clock", "3 o'clock",
            ["let's play at two o'clock in the park"]),
         mc("Who is ill?", "Ben", "Kim", "The girl's brother", ["ben is ill"]),
         mc("Where will they play football?", "In the park", "At school", "On the playground",
            ["at two o'clock in the park"]),
     ], "That is the end of Part 1."))

item("ket-l10", 1, "The lost bag", "听一段对话，选出正确答案。", say_choice(
     "You will hear a boy talking to a woman at the bus station.", [
         ("F", "Good morning. Can I help you?"),
         ("M", "Yes, please. I can't find my bag."),
         ("F", "Oh dear. What colour is it?"),
         ("M", "It's blue. It has a picture of a robot on it."),
         ("F", "I see. What is in the bag?"),
         ("M", "My English book and my lunch."),
         ("F", "A blue bag with a robot? Yes, here it is. Someone found it on the number six bus."),
         ("M", "Oh, thank you!"),
     ], [
         mc("What colour is the bag?", "Blue", "Red", "Green", ["it's blue it has a picture of a robot"]),
         mc("What is on the bag?", "A picture of a robot", "A picture of a cat", "A picture of a car",
            ["it has a picture of a robot on it"]),
         mc("What is in the bag?", "An English book and a lunch", "A Maths book and a lunch",
            "An English book and a ball", ["my english book and my lunch"]),
         mc("Where was the bag found?", "On the number six bus", "At school", "In a shop",
            ["someone found it on the number six bus"]),
     ], "That is the end of Part 1."))

item("ket-l11", 1, "The new pupil", "听两个同学的对话，选出正确答案。", say_choice(
     "You will hear two children talking about a new girl in their class.", [
         ("F", "Is that the new girl in our class?"),
         ("M", "Yes, her name is Maria. She's from Spain."),
         ("F", "How old is she?"),
         ("M", "She's ten, like us. She lives near the park, in Green Street."),
         ("F", "Does she like sport?"),
         ("M", "Yes, she plays tennis, and she can swim very fast."),
     ], [
         mc("Where is Maria from?", "Spain", "Italy", "France", ["she's from spain"]),
         mc("How old is Maria?", "10", "9", "11", ["she's ten like us"]),
         mc("Where does Maria live?", "In Green Street", "In Park Street", "Near the school",
            ["she lives near the park in green street"]),
         mc("What can Maria do very fast?", "Swim", "Run", "Ride a bike", ["she can swim very fast"]),
     ], "That is the end of Part 1."))

# ───────────────────────────── Part 2：独白，笔记填空
item("ket-l03", 2, "Camping weekend", "听一段师生对话，补全笔记，每空一词。", say_mono(
     "You will hear a teacher telling students about a camping weekend.", [
         ("M", "Right, everyone! On Saturday we're going camping by Green Lake. Please meet at school at half past "
               "eight, because the bus leaves at nine."),
         ("F", "What should we bring, Mr Green?"),
         ("M", "Good question. Bring warm clothes. It gets cold at night near the lake. And bring a hat, because "
               "the sun is strong in the morning."),
         ("F", "Can we swim in the lake?"),
         ("M", "No, the water is too cold. But you can ride bikes, so don't forget your bike if you want! And one "
               "more thing: bring your own lunch for Saturday."),
         ("F", "What about dinner?"),
         ("M", "We'll cook dinner together in the evening. We'll make soup and bread. Sunday morning we walk in "
               "the hills, and we come back to school at four in the afternoon."),
     ], "Now complete the notes. You will hear the talk again.", "That is the end of Part 2."), [
    gap("The students will go camping near a ____.", "lake", "hill", "river", ["we're going camping by green lake"]),
    gap("It gets cold at ____.", "night", "morning", "afternoon", ["it gets cold at night near the lake"]),
    gap("The students need to bring their own ____ for Saturday.", "lunch", "breakfast", "dinner",
        ["bring your own lunch for saturday"]),
    gap("For dinner, they will make soup and ____.", "bread", "rice", "noodles", ["we'll make soup and bread"]),
    gap("They come back to school at ____ o'clock on Sunday.", "four", "two", "nine",
        ["we come back to school at four in the afternoon"]),
])

item("ket-l12", 2, "Art club", "听一段独白，补全笔记，每空一词。", say_mono(
     "You will hear a teacher telling students about an art club. Listen and complete each question.", [
         ("F", "Hello everyone. I'm Miss Taylor, and I want to tell you about our art club. We meet on Tuesdays "
               "after school, from four to five o'clock, in Room twelve. It doesn't cost anything, but you need "
               "to bring your own pencils. This month we are learning to draw animals, and next month we will "
               "paint pictures of the sea. At the end of the term we'll visit the city museum to look at some "
               "famous paintings. So come and join us. It's a lot of fun!"),
     ], "Now complete the notes. You will hear the talk again.", "That is the end of Part 2."), [
    gap("The art club meets on ____ after school.", "Tuesdays", "Mondays", "Fridays",
        ["we meet on tuesdays after school"]),
    gap("The club is in Room ____.", "12", "14", "20", ["in room twelve"]),
    gap("Students need to bring their own ____.", "pencils", "paints", "paper", ["bring your own pencils"]),
    gap("This month they are learning to draw ____.", "animals", "trees", "people",
        ["we are learning to draw animals"]),
    gap("At the end of the term they will visit the city ____.", "museum", "zoo", "park",
        ["we'll visit the city museum"]),
])

item("ket-l13", 2, "Harry's party", "听一段电话留言，补全笔记，每空一词。", say_mono(
     "You will hear a boy leaving a phone message about his birthday party. Listen and complete each question.", [
         ("M", "Hi, this is Harry. I'm calling about my birthday party. It's on Saturday, the fifteenth of June. "
               "No, wait. I'm sorry, I mean the fifteenth of July. My birthday is in July."),
         ("M", "We're having a party in my garden from three o'clock to six. My mum will make pizza and a big "
               "chocolate cake."),
         ("M", "Please bring your swimming clothes. We have a new pool in the garden! And could you bring some "
               "juice? Call me before Friday, so I know how many people are coming."),
     ], "Now complete the notes. You will hear the message again.", "That is the end of Part 2."), [
    gap("Harry's party is on the fifteenth of ____.", "July", "June", "May", ["i mean the fifteenth of july"]),
    gap("The party is in Harry's ____.", "garden", "house", "park", ["a party in my garden"]),
    gap("The party starts at ____ o'clock.", "3", "5", "6", ["from three o'clock to six"]),
    gap("Harry's mum will make pizza and a chocolate ____.", "cake", "ice cream", "biscuits",
        ["pizza and a big chocolate cake"]),
    gap("There is a new ____ in the garden.", "pool", "tent", "treehouse", ["we have a new pool in the garden"]),
])

item("ket-l14", 2, "Swimming lessons", "听一段通知，补全笔记，每空一词。", say_mono(
     "You will hear some information about swimming lessons for children. Listen and complete each question.", [
         ("F", "Hello. Here is some information about swimming lessons for children this summer. The lessons are "
               "at the River Pool, on Market Street. There are lessons every day, but the lessons for eight to "
               "ten year olds are on Mondays and Thursdays, at nine o'clock in the morning."),
         ("F", "Each lesson is forty-five minutes and costs three pounds. Children need to bring a towel and a "
               "swimming hat. The pool sells hats for one pound, if you need one. The first lesson is on the "
               "first of July."),
     ], "Now complete the notes. You will hear the information again.", "That is the end of Part 2."), [
    gap("The lessons are at the ____ Pool.", "River", "Green", "City", ["the lessons are at the river pool"]),
    gap("Lessons for eight to ten year olds are on Mondays and ____.", "Thursdays", "Tuesdays", "Fridays",
        ["on mondays and thursdays"]),
    gap("Each lesson costs ____.", "3 pounds", "4 pounds", "5 pounds", ["costs three pounds"]),
    gap("Children need to bring a towel and a swimming ____.", "hat", "bag", "suit",
        ["a towel and a swimming hat"]),
    gap("The first lesson is on the first of ____.", "July", "June", "August",
        ["the first lesson is on the first of july"]),
])

item("ket-l15", 2, "Welcome to our school", "听校长介绍学校，补全笔记，每空一词。", say_mono(
     "You will hear the head teacher of a school talking to new students. Listen and complete each question.", [
         ("M", "Good morning, and welcome to Green Park School. I'm Mr Lee, the head teacher, and I'm going to "
               "tell you about our school day. School starts at twenty-five past eight, and the first lesson is "
               "English. Lunch is at twelve o'clock in the dining hall. Children can buy food there, or bring "
               "their own."),
         ("M", "In the afternoon there are two more lessons, and school finishes at three o'clock. After school "
               "there are clubs, like chess, art and football. They finish at four thirty. If you have any "
               "questions, please come and see me in my office. It's next to the library."),
     ], "Now complete the notes. You will hear the talk again.", "That is the end of Part 2."), [
    gap("School starts at ____ past eight.", "25", "20", "15", ["school starts at twenty five past eight"]),
    gap("Lunch is in the ____.", "dining hall", "classroom", "playground",
        ["lunch is at twelve o'clock in the dining hall"]),
    gap("School finishes at ____ o'clock.", "3", "2", "4", ["school finishes at three o'clock"]),
    gap("The after-school clubs finish at ____.", "4:30", "4:00", "5:30", ["they finish at four thirty"]),
    gap("Mr Lee's office is next to the ____.", "library", "hall", "dining hall", ["it's next to the library"]),
])

item("ket-l16", 2, "The new sports centre", "听一段介绍，补全笔记，每空一词。", say_mono(
     "You will hear a woman talking about a new sports centre. Listen and complete each question.", [
         ("F", "Hello. I want to tell you about the new sports centre in our town. It opened last Saturday, and "
               "it's really great. It's on Station Road, next to the train station. It's open every day from "
               "seven in the morning until nine at night."),
         ("F", "On Saturdays and Sundays there are special classes for children. My son does karate on Saturday "
               "mornings, and my daughter plays basketball on Sunday afternoons. The classes are five pounds "
               "each, but your first class is free. So come and try it!"),
     ], "Now complete the notes. You will hear the talk again.", "That is the end of Part 2."), [
    gap("The sports centre is on ____ Road.", "Station", "Market", "School", ["it's on station road"]),
    gap("It opens at ____ in the morning.", "7 o'clock", "6 o'clock", "8 o'clock", ["from seven in the morning"]),
    gap("The sports centre is next to the ____.", "train station", "bus station", "hospital",
        ["next to the train station"]),
    gap("The woman's son does ____ on Saturday mornings.", "karate", "tennis", "football",
        ["my son does karate on saturday mornings"]),
    gap("Your first class is ____.", "free", "5 pounds", "2 pounds", ["your first class is free"]),
])

# ───────────────────────────── Part 3：对话，三选一
item("ket-l17", 3, "Which film?", "听一段对话，选出正确答案。", say_choice(
     "You will hear a boy and a girl talking about films.", [
         ("F", "What do you want to do this afternoon?"),
         ("M", "Let's go to the cinema. There's a new film about a dog that can fly."),
         ("F", "Hmm. I don't like that kind of film. I'd like to see the one about the princess in the mountain."),
         ("M", "But that's too long. It's three hours! Let's see the funny film about the family on holiday."),
         ("F", "OK, good idea. What time does it start?"),
         ("M", "At half past two. Let's get there at two, and buy some popcorn."),
     ], [
         mc("Which film will they see?", "A funny film about a family on holiday", "A film about a flying dog",
            "A film about a princess", ["the funny film about the family on holiday"]),
         mc("Why doesn't the boy want to see the film about the princess?", "It's too long", "It's too old",
            "It's too frightening", ["but that's too long it's three hours"]),
         mc("What time does the film start?", "2:30", "2:00", "3:00", ["at half past two"]),
         mc("What will they buy?", "Popcorn", "Ice cream", "Juice", ["buy some popcorn"]),
     ], "That is the end of Part 3."))

item("ket-l18", 3, "Homework", "听两个同学的对话，选出正确答案。", say_choice(
     "You will hear two children talking about their homework.", [
         ("F", "Did you do the Maths homework?"),
         ("M", "Not yet. I don't understand question three."),
         ("F", "I can help you. It's about time. You have to change hours into minutes."),
         ("M", "Oh, I see. One hour is sixty minutes. Is the English homework difficult?"),
         ("F", "No, it's easy. We have to write five sentences about our family."),
         ("M", "Great. I'll do that tonight. I want to play football first!"),
     ], [
         mc("Which Maths question does the boy not understand?", "Question 3", "Question 2", "Question 4",
            ["i don't understand question three"]),
         mc("What is question three about?", "Changing hours into minutes", "Adding numbers", "Telling the time",
            ["you have to change hours into minutes"]),
         mc("How many sentences do they need to write?", "Five", "Three", "Six",
            ["write five sentences about our family"]),
         mc("What does the boy want to do first?", "Play football", "Do his homework", "Watch television",
            ["i want to play football first"]),
     ], "That is the end of Part 3."))

item("ket-l19", 3, "The picnic", "听一段对话，选出正确答案。", say_choice(
     "You will hear two friends planning a picnic.", [
         ("M", "Let's have a picnic on Sunday."),
         ("F", "Good idea. Let's go to the lake."),
         ("M", "No, not there. It's too far away. It's an hour on the bus. Let's go to the park behind the school."),
         ("F", "OK. I'll make sandwiches and bring some fruit. Can you bring something to drink?"),
         ("M", "Yes, I'll bring some orange juice. And what time shall we meet?"),
         ("F", "At eleven o'clock, at my house. Don't be late!"),
     ], [
         mc("Where will they have the picnic?", "In the park behind the school", "By the lake", "In a garden",
            ["the park behind the school"]),
         mc("Why doesn't the boy want to go to the lake?", "It's too far away", "It's too cold",
            "There are no buses", ["it's too far away"]),
         mc("What will the girl bring?", "Sandwiches and fruit", "Juice and cake", "Sandwiches and juice",
            ["i'll make sandwiches and bring some fruit"]),
         mc("What time will they meet?", "11 o'clock", "10 o'clock", "12 o'clock",
            ["at eleven o'clock at my house"]),
     ], "That is the end of Part 3."))

item("ket-l20", 3, "A new bike", "听一段对话，选出正确答案。", say_choice(
     "You will hear a girl talking to her dad about a new bike.", [
         ("F", "Dad, my bike is too small now. Can I have a new one?"),
         ("M", "Well, your birthday is next month. What kind do you want?"),
         ("F", "A red one, with big wheels, like Emma's."),
         ("M", "Red? I thought your favourite colour was purple."),
         ("F", "It was, but now I like red best. How much is a new bike?"),
         ("M", "About eighty pounds. That's a lot of money. Maybe for your birthday we can buy one together. "
               "You pay half, with the money from your grandpa."),
         ("F", "Great! I'll take good care of it."),
     ], [
         mc("What colour bike does the girl want?", "Red", "Purple", "Blue", ["a red one with big wheels"]),
         mc("When is the girl's birthday?", "Next month", "Next week", "Next year",
            ["your birthday is next month"]),
         mc("How much is a new bike?", "About 80 pounds", "About 18 pounds", "About 100 pounds",
            ["about eighty pounds"]),
         mc("Who gave the girl some money?", "Her grandpa", "Her grandma", "Her uncle",
            ["with the money from your grandpa"]),
     ], "That is the end of Part 3."))

item("ket-l21", 3, "The school play", "听两个同学的对话，选出正确答案。", say_choice(
     "You will hear two children talking about the school play.", [
         ("M", "Are you in the school play this year?"),
         ("F", "Yes! I'm the queen."),
         ("M", "The queen? That's great. Do you have to say a lot of words?"),
         ("F", "Yes, and I have to sing a song too. I'm a little nervous."),
         ("M", "When is the play?"),
         ("F", "It's on Friday evening at seven o'clock, in the school hall. My parents are coming to watch. "
               "Are you coming?"),
         ("M", "I'd love to, but I have a football match on Friday evening. Sorry!"),
     ], [
         mc("Who is the girl in the play?", "The queen", "A teacher", "A singer", ["i'm the queen"]),
         mc("What does the girl have to do?", "Say words and sing a song", "Dance", "Play music",
            ["i have to sing a song too"]),
         mc("When is the play?", "On Friday evening", "On Saturday evening", "On Friday afternoon",
            ["it's on friday evening at seven o'clock"]),
         mc("Why can't the boy come to the play?", "He has a football match", "He is ill",
            "He has too much homework", ["i have a football match on friday evening"]),
     ], "That is the end of Part 3."))

item("ket-l22", 3, "A new jacket", "听一段对话，选出正确答案。", say_choice(
     "You will hear two friends talking about buying a jacket.", [
         ("F", "I need a new jacket for the winter."),
         ("M", "Me too. Look at this blue one. It's only twenty pounds."),
         ("F", "It's nice, but I need a bigger size. This one is too small. I like the green one."),
         ("M", "The green one is thirty pounds. That's quite expensive."),
         ("F", "I know, but I've saved my pocket money for three months. And green is my favourite colour."),
         ("M", "OK! Let's ask for a bigger size."),
     ], [
         mc("How much is the blue jacket?", "20 pounds", "30 pounds", "13 pounds", ["it's only twenty pounds"]),
         mc("Why doesn't the girl like the blue jacket?", "It's too small", "It's too expensive",
            "It's the wrong colour", ["this one is too small i like the green one"]),
         mc("What is the girl's favourite colour?", "Green", "Blue", "White", ["green is my favourite colour"]),
         mc("How did the girl get her money?", "She saved her pocket money", "Her grandmother gave it to her",
            "She sold her old clothes", ["i've saved my pocket money for three months"]),
     ], "That is the end of Part 3."))

# ───────────────────────────── Part 4：独白，笔记填空
item("ket-l04", 4, "My best friend", "听一段独白，补全笔记，每空一词。", say_mono(
     "You will hear a girl talking about her best friend. Listen and complete each question.", [
         ("F", "Hi, my name is Lucy. My best friend is May. She is eleven years old, one year older than me. "
               "May is tall and she has long black hair."),
         ("F", "May likes sports very much. She plays basketball every Tuesday and Thursday after school. She is "
               "in our school team!"),
         ("F", "I like sport too, but my favourite subject at school is Art. May helps me with Maths, and I help "
               "her with Drawing. We often do homework together at my house on Sundays."),
         ("F", "Next month, May wants to learn how to cook. I will teach her to make noodles. It's my favourite food!"),
     ], "Now complete the notes. You will hear the talk again.", "That is the end of Part 4."), [
    gap("May is ____ years old.", "11", "10", "12", ["she is eleven years old"]),
    gap("May plays ____ after school.", "basketball", "football", "tennis",
        ["she plays basketball every tuesday and thursday after school"]),
    gap("Lucy's favourite subject is ____.", "Art", "Maths", "Music",
        ["my favourite subject at school is art"]),
    gap("They do homework together on ____.", "Sundays", "Saturdays", "Tuesdays",
        ["we often do homework together at my house on sundays"]),
    gap("Lucy will teach May to make ____.", "noodles", "rice", "cakes", ["i will teach her to make noodles"]),
])

item("ket-l23", 4, "My town", "听一段独白，补全笔记，每空一词。", say_mono(
     "You will hear a boy talking about the town where he lives. Listen and complete each question.", [
         ("M", "Hi, my name is Tom, and I live in a small town called Bridgeport. It's near the sea. There are "
               "about five thousand people living here. The town has one school, a hospital, two parks and a "
               "market."),
         ("M", "The market is open every Saturday morning, and you can buy fruit, vegetables and fresh fish "
               "there. My favourite place is the beach. In the summer, my friends and I swim and play volleyball "
               "there. I like my town because it's quiet, and everyone is friendly."),
     ], "Now complete the notes. You will hear the talk again.", "That is the end of Part 4."), [
    gap("Tom lives in a town called ____.", "Bridgeport", "Newtown", "Kingston",
        ["i live in a small town called bridgeport"]),
    gap("About ____ people live in the town.", "5,000", "500", "50,000",
        ["there are about five thousand people living here"]),
    gap("The town has one school, a hospital, two parks and a ____.", "market", "cinema", "swimming pool",
        ["two parks and a market"]),
    gap("The market is open every ____ morning.", "Saturday", "Sunday", "Wednesday",
        ["the market is open every saturday morning"]),
    gap("Tom's favourite place is the ____.", "beach", "park", "market", ["my favourite place is the beach"]),
])

item("ket-l24", 4, "My pet rabbit", "听一段独白，补全笔记，每空一词。", say_mono(
     "You will hear a girl talking about her pet rabbit. Listen and complete each question.", [
         ("F", "Hello. I'm Alice, and I want to tell you about my pet rabbit, Snowy. He's two years old, and "
               "he's white, with long ears. He lives in a small house in the garden. But every evening he comes "
               "into the house, and plays in the living room."),
         ("F", "Snowy eats carrots, apples and special rabbit food. He drinks a lot of water too. In the morning "
               "my brother cleans the rabbit house, and in the evening I give Snowy his food. He's really funny, "
               "and I love him a lot."),
     ], "Now complete the notes. You will hear the talk again.", "That is the end of Part 4."), [
    gap("Alice's pet is a ____.", "rabbit", "hamster", "cat", ["my pet rabbit snowy"]),
    gap("Snowy is ____ years old.", "2", "3", "1", ["he's two years old"]),
    gap("Snowy plays in the ____.", "living room", "kitchen", "bedroom", ["plays in the living room"]),
    gap("In the morning, Alice's brother cleans the rabbit ____.", "house", "food", "water",
        ["my brother cleans the rabbit house"]),
    gap("Alice gives Snowy his food in the ____.", "evening", "morning", "afternoon",
        ["in the evening i give snowy his food"]),
])

item("ket-l25", 4, "A famous footballer", "听一段独白，补全笔记，每空一词。", say_mono(
     "You will hear a man talking about a famous football player. Listen and complete each question.", [
         ("M", "Today I'm going to tell you about a famous football player, Jack King. He was born on the "
               "fourth of May, in nineteen ninety-eight, in London. He started playing football when he was six "
               "years old, at his school."),
         ("M", "He's very tall, one metre ninety, and very fast. His team plays in a big stadium with sixty "
               "thousand seats. Jack scores a lot of goals. In his free time he likes cooking for his family, "
               "and reading books about history."),
     ], "Now complete the notes. You will hear the talk again.", "That is the end of Part 4."), [
    gap("Jack King was born in ____.", "London", "Liverpool", "Manchester", ["in london"]),
    gap("He was born in ____.", "1998", "1989", "1988", ["in nineteen ninety eight in london"]),
    gap("He started playing football when he was ____.", "6", "9", "16", ["when he was six years old"]),
    gap("His team plays in a stadium with ____ seats.", "60,000", "16,000", "6,000",
        ["a big stadium with sixty thousand seats"]),
    gap("In his free time, Jack likes cooking and ____.", "reading books", "swimming", "playing tennis",
        ["and reading books about history"]),
])

item("ket-l26", 4, "A day at the castle", "听一段独白，补全笔记，每空一词。", say_mono(
     "You will hear a girl talking about a school trip. Listen and complete each question.", [
         ("F", "Last Friday my class went to a castle. It was the best school trip ever! We left school at eight "
               "o'clock in the morning, and travelled there by coach. The journey took about an hour and a half."),
         ("F", "When we arrived, a guide called Mrs Black showed us the castle. We saw the old kitchen, some very "
               "big bedrooms, and lots of very old weapons. Then we ate our lunch in the garden."),
         ("F", "After lunch we climbed to the top of the tower. I counted one hundred and twenty steps! We came "
               "back to school at four o'clock. I was very tired, but very happy."),
     ], "Now complete the notes. You will hear the talk again.", "That is the end of Part 4."), [
    gap("The class went to a ____.", "castle", "museum", "zoo", ["my class went to a castle"]),
    gap("They travelled there by ____.", "coach", "train", "boat", ["travelled there by coach"]),
    gap("The guide was called Mrs ____.", "Black", "Brown", "Green", ["a guide called mrs black"]),
    gap("They ate their lunch in the ____.", "garden", "kitchen", "classroom", ["we ate our lunch in the garden"]),
    gap("The girl counted ____ steps.", "120", "100", "200", ["i counted one hundred and twenty steps"]),
])

# ───────────────────────────── Part 5：对话，信息填空（含拼写名字、数字）
item("ket-l27", 5, "Joining the chess club", "听一段对话，补全登记表，每空一词。", say_mono(
     "You will hear a boy talking to a woman about joining a chess club. Listen and complete each question.", [
         ("M", "Hello, I'd like to join the chess club, please."),
         ("F", "Of course. What's your name?"),
         ("M", "It's David. D, A, V, I, D."),
         ("F", "Thank you, David. How old are you?"),
         ("M", "I'm eleven."),
         ("F", "And what's your address?"),
         ("M", "It's fourteen, Park Road."),
         ("F", "Can you say that again? Fourteen?"),
         ("M", "That's right. Fourteen, Park Road."),
         ("F", "OK. The club meets on Friday evenings. Can you come on Friday?"),
         ("M", "No, sorry, I play football on Fridays. I can come on Thursdays."),
         ("F", "Hmm, let me see. Yes, there's also a Thursday group. It costs six pounds a month."),
     ], "Now listen and complete the questions. You will hear the conversation again.",
     "That is the end of Part 5."), [
    gap("Name: ____ (D-A-V-I-D)", "David", "Davit", "Daved", ["it's david d a v i d"]),
    gap("Age: ____", "11", "12", "10", ["i'm eleven"]),
    gap("Address: ____ Park Road", "14", "40", "41", ["it's fourteen park road"]),
    gap("Day: ____", "Thursday", "Friday", "Wednesday", ["i can come on thursdays"]),
    gap("Price: ____ pounds a month", "6", "5", "60", ["it costs six pounds a month"]),
])

item("ket-l28", 5, "Tennis lessons", "听一段对话，补全信息，每空一词。", say_mono(
     "You will hear a girl talking to a man about tennis lessons. Listen and complete each question.", [
         ("F", "Hello, I'd like to come to the tennis lessons at your club."),
         ("M", "Great! What's your name, please?"),
         ("F", "It's Emma. E, M, M, A."),
         ("M", "Emma. And how old are you?"),
         ("F", "I'm nine. I'll be ten in April."),
         ("M", "Fine. We have lessons for eight to eleven year olds. Which day can you come?"),
         ("F", "On Mondays. I'm busy on Wednesdays."),
         ("M", "OK, Monday. The lessons are from four o'clock to five."),
         ("F", "And how much are they?"),
         ("M", "It's eight pounds a lesson. Please bring your own racket, and some water."),
     ], "Now listen and complete the questions. You will hear the conversation again.",
     "That is the end of Part 5."), [
    gap("Name: ____ (E-M-M-A)", "Emma", "Ema", "Emmha", ["it's emma e m m a"]),
    gap("Age: ____", "9", "10", "8", ["i'm nine i'll be ten in april"]),
    gap("Day: ____", "Monday", "Wednesday", "Friday", ["on mondays i'm busy on wednesdays"]),
    gap("Lesson time: from ____ o'clock", "4", "5", "3", ["the lessons are from four o'clock to five"]),
    gap("Price: ____ pounds a lesson", "8", "5", "18", ["it's eight pounds a lesson"]),
    gap("Bring: your own racket and some ____", "water", "juice", "food", ["your own racket and some water"]),
])

item("ket-l29", 5, "A boat trip", "听一段对话，补全信息，每空一词。", say_mono(
     "You will hear a boy talking to a woman about a boat trip. Listen and complete each question.", [
         ("M", "Hello. I'd like to buy a ticket for the boat trip to the island."),
         ("F", "Certainly. What's your name?"),
         ("M", "It's Sam. S, A, M."),
         ("F", "Thank you, Sam. There's a trip this afternoon at three o'clock, and one on Saturday morning at ten."),
         ("M", "The one this afternoon, please."),
         ("F", "OK. How old are you?"),
         ("M", "I'm twelve."),
         ("F", "So you need a child's ticket. That's four pounds. And what's your phone number?"),
         ("M", "It's seven four five, eight nine two."),
         ("F", "Seven four five, eight nine two. Thank you. Have a good trip!"),
     ], "Now listen and complete the questions. You will hear the conversation again.",
     "That is the end of Part 5."), [
    gap("Name: ____ (S-A-M)", "Sam", "Ben", "Dan", ["it's sam s a m"]),
    gap("Trip: ____", "This afternoon", "Saturday morning", "Sunday morning", ["the one this afternoon please"]),
    gap("Age: ____", "12", "11", "13", ["i'm twelve"]),
    gap("Ticket price: ____ pounds", "4", "14", "5", ["that's four pounds"]),
    gap("Phone number: ____", "745892", "745829", "754892", ["it's seven four five eight nine two"]),
])

item("ket-l30", 5, "Lily's party", "听一段电话对话，补全信息，每空一词。", say_mono(
     "You will hear two friends talking on the phone about a party. Listen and complete each question.", [
         ("F", "Hi Jack. It's Lily. Are you coming to my party on Saturday?"),
         ("M", "Yes, I'd love to. What time does it start?"),
         ("F", "At two o'clock. My address is fifty-seven, Station Road."),
         ("M", "Five seven, or five one?"),
         ("F", "Five seven. S, T, A, T, I, O, N. Station Road."),
         ("M", "OK. Shall I bring something to eat?"),
         ("F", "Yes, please. Could you bring some biscuits? My cousin Lucy is coming too. She's allergic to "
               "chocolate, so please, no chocolate."),
         ("M", "OK, biscuits without chocolate. I'll also bring my new football game."),
         ("F", "Great! See you on Saturday."),
     ], "Now listen and complete the questions. You will hear the conversation again.",
     "That is the end of Part 5."), [
    gap("Party day: ____", "Saturday", "Sunday", "Friday", ["my party on saturday"]),
    gap("Time: ____ o'clock", "2", "12", "3", ["at two o'clock my address is fifty seven station road"]),
    gap("Address: ____ Station Road", "57", "51", "75", ["my address is fifty seven station road"]),
    gap("Bring: some ____", "biscuits", "cake", "chocolate", ["could you bring some biscuits"]),
    gap("Lucy is Lily's ____", "cousin", "sister", "friend", ["my cousin lucy is coming too"]),
])

item("ket-l31", 5, "A train ticket", "听一段对话，补全信息，每空一词。", say_mono(
     "You will hear a girl buying a train ticket. Listen and complete each question.", [
         ("F", "Hello. A ticket to Cambridge, please."),
         ("M", "Single or return?"),
         ("F", "A return ticket, please. How much is it?"),
         ("M", "A return ticket is thirteen pounds. How old are you?"),
         ("F", "I'm thirteen."),
         ("M", "Oh, for thirteen year olds it's cheaper. It's only ten pounds."),
         ("F", "OK. What time is the next train?"),
         ("M", "There's one at half past nine, and one at ten past ten."),
         ("F", "I'll take the half past nine. When does it arrive in Cambridge?"),
         ("M", "At eleven."),
     ], "Now listen and complete the questions. You will hear the conversation again.",
     "That is the end of Part 5."), [
    gap("Going to: ____", "Cambridge", "Oxford", "London", ["a ticket to cambridge please"]),
    gap("Ticket type: ____", "return", "single", "student", ["a return ticket please"]),
    gap("Girl's age: ____", "13", "12", "30", ["i'm thirteen"]),
    gap("Train time: ____", "half past nine", "ten past ten", "half past ten", ["i'll take the half past nine"]),
    gap("Arrives at ____ o'clock", "11", "10", "12", ["at eleven"]),
])


# ───────────────────────────── 自检
def check(items):
    errs = []
    ids = [i["id"] for i in items]
    if len(ids) != len(set(ids)):
        errs.append("编号重复")
    for it in items:
        text = norm(" ".join(t for _, t in it["script"]))
        speakers = {s for s, _ in it["script"]}
        if not speakers <= {"N", "M", "F"}:
            errs.append(f"{it['id']} 说话人代码异常 {speakers - {'N', 'M', 'F'}}")
        if it["part"] not in (1, 2, 3, 4, 5):
            errs.append(f"{it['id']} 题型代码异常")
        # 材料必须读两遍：去掉旁白后，台词序列应左右对称
        body = [t for s, t in it["script"] if s != "N"]
        h = len(body) // 2
        if len(body) % 2 or body[:h] != body[h:]:
            errs.append(f"{it['id']} 材料没有完整读两遍")
        if len(it["questions"]) < 3:
            errs.append(f"{it['id']} 题目少于 3 道")
        for k, q in enumerate(it["questions"]):
            tag = f"{it['id']} 第{k + 1}题"
            opts = [str(o) for o in q["options"]]
            if len(opts) != 3 or len({norm(o) for o in opts}) != 3:
                errs.append(f"{tag} 选项不是 3 个互不相同的: {opts}")
            if norm(str(q["answer"])) not in [norm(o) for o in opts]:
                errs.append(f"{tag} 答案不在选项里")
            # 答案必须在录音原话里出现
            if not any(norm(h) in text for h in q["heard"]):
                errs.append(f"{tag} 答案的原话不在录音里: {q['heard']}")
            if it["part"] in (2, 4, 5) and "____" not in q["q"]:
                errs.append(f"{tag} 填空题题干没有空格 ____")
            if it["part"] in (1, 3) and q.get("kind") != "choice":
                errs.append(f"{tag} 选择题题型标记不对")
    return errs


if __name__ == "__main__":
    bad = check(ITEMS)
    for b in bad:
        print("✗", b)
    if bad:
        sys.exit(f"自检未通过：{len(bad)} 处")
    cnt = {p: sum(1 for i in ITEMS if i["part"] == p) for p in range(1, 6)}
    n_q = sum(len(i["questions"]) for i in ITEMS)
    if "--dry-run" not in sys.argv:
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(ITEMS, f, ensure_ascii=False, indent=1)
    print(f"OK {len(ITEMS)} 段 / {n_q} 题  各题型 {cnt} -> {OUT}")
